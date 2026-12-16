"""Engram v0.44 staging import: finalized, verified COPY only.

Never mounts or gives Engram the original detention tree, disc, or drive.
Engram job fields are diagnostic unless an independently supported source match
can be attributed to the exact staged copy; no values are invented.
"""
import hashlib
import json
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit


class EngramClient:
    def __init__(self, endpoint, staging, *, request=None, pause=time.sleep,
                 max_wait=1800, poll_seconds=2):
        parsed = urlsplit(endpoint)
        if (parsed.scheme != 'http' or parsed.hostname not in ('127.0.0.1', '::1') or
                not parsed.port or parsed.path not in ('', '/') or parsed.query or parsed.fragment or
                parsed.username or parsed.password):
            raise ValueError('Engram requires an explicit loopback-only endpoint')
        self.endpoint = endpoint.rstrip('/')
        self.staging = Path(staging)
        self.request = request or self._request
        self.pause = pause
        self.max_wait, self.poll_seconds = max_wait, poll_seconds

    def _request(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.endpoint + path, data=data, method=method,
                                     headers={'Content-Type': 'application/json'})
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                raise ValueError('Engram redirected an import or result request')
        with urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect).open(req, timeout=20) as resp:
            raw = resp.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError('oversized Engram response')
        return json.loads(raw)

    def analyze(self, store, cycle, source, *, max_wait=None):
        max_wait = self.max_wait if max_wait is None else max_wait
        row = store.source(cycle, source)
        if row is None:
            return {'status': 'unavailable', 'error': 'source missing'}
        evidence = json.loads(row['evidence'])
        scope = json.loads(store.cycle(cycle)['evidence'])
        detention = Path(scope.get('detention_root', store.path.parent.resolve() / 'detention'))
        original = Path(row['path'])
        if (row['state'] != 'complete' or evidence.get('verified') is not True or
                 not isinstance(evidence.get('sha256'), str) or original.is_symlink() or
                 original.suffix.lower() != '.mkv' or not original.is_file() or
                 not detention.is_absolute() or detention.is_symlink() or
                 original.parent.resolve() != detention / cycle / f'source-{source}'):
            return {'status': 'ineligible', 'error': 'only verified detained video copies can be imported'}
        stage = self.staging / f'uarm-{cycle}-source-{source}'
        if self.staging.is_symlink() or stage.exists() or stage.is_symlink():
            return {'status': 'unavailable', 'error': 'staging location unsafe or already used'}
        try:
            config = self.request('GET', '/api/config')
            flags = ('enable_fingerprint_contributions', 'discdb_contributions_enabled',
                     'fingerprint_disclosure_accepted')
            if not isinstance(config, dict) or any(config.get(flag) is not False for flag in flags):
                return {'status': 'unavailable', 'error': 'Engram privacy settings not verified disabled'}
            category = store.cycle(cycle)['category']
            if category not in ('movie', 'tv'):
                return {'status': 'ineligible', 'error': 'Engram imports only detained movie/TV files'}
            stage.mkdir(parents=True, exist_ok=False)
            copy = stage / original.name
            digest = hashlib.sha256()
            with original.open('rb') as src, copy.open('xb') as out:
                for block in iter(lambda: src.read(1024 * 1024), b''):
                    out.write(block)
                    digest.update(block)
            if digest.hexdigest() != evidence['sha256'] or copy.stat().st_size != evidence.get('bytes'):
                return {'status': 'unavailable', 'error': 'staged copy differs from verified original'}
            # Classification is a scan-derived hint, not an independently
            # identified title or episode. Do not feed a vision vote back as
            # purportedly independent Engram evidence.
            started = self.request('POST', '/api/staging/import',
                {'staging_path': '/staging/' + stage.name, 'content_type': category})
            if started.get('status') != 'created' or type(started.get('job_id')) is not int:
                return {'status': 'unavailable', 'import_response': started,
                        'error': 'Engram import did not create a job'}
            job_id = started['job_id']
            deadline = time.monotonic() + max_wait
            while time.monotonic() < deadline:
                job = self.request('GET', f'/api/jobs/{job_id}')
                if job.get('state') in ('completed', 'failed', 'review_needed', 'error', 'cancelled'):
                    titles = self.request('GET', f'/api/jobs/{job_id}/titles')
                    result = {'status': 'complete' if job['state'] == 'completed' else 'unresolved',
                              'job': job, 'titles': titles, 'job_id': job_id,
                               'staged_copy': str(copy), 'sources': {},
                               'tmdb_configured': config.get('tmdb_configured') is True,
                               'staging_path': '/staging/' + stage.name,
                               'staged_sha256': evidence['sha256']}
                    # Raw responses remain available for manual comparison. Do
                    # not infer source mapping from title order or a renamed path.
                    for title in titles if isinstance(titles, list) else []:
                        if not isinstance(title, dict):
                            continue
                        if Path(title.get('organized_from') or '').name != copy.name:
                            continue
                        episode = title.get('matched_episode')
                        if (job.get('content_type') == 'tv' and isinstance(episode, str) and
                                episode.startswith('S') and 'E' in episode):
                            try:
                                season, number = (int(x) for x in episode[1:].split('E', 1))
                            except ValueError:
                                continue
                            result['sources'][str(source)] = {
                                'facts': {'series': job.get('tmdb_name'), 'season': season,
                                          'episode': number, 'source_id': source},
                                'source_mapping_verified': True,
                                 'support': {'kind': 'subtitle-match' if title.get('match_source') == 'subtitle' else 'unverified',
                                             'confidence': title.get('match_confidence'),
                                             'independent': False,
                                             'reason': 'Engram match provenance not proven independent of disc-derived subtitles'}}
                    # AILA-396: chunk votes, runner-ups and references decide
                    # whether the match is strong (see engram_evidence.strength).
                    match = EngramVerifier.interpret(job, titles, copy.name, stage.name)
                    if match.get('status') == 'matched':
                        result['sources'].setdefault(str(source), {})['match'] = match
                    return result
                self.pause(self.poll_seconds)
            return {'status': 'unavailable', 'job_id': job_id, 'error': 'Engram result deadline exceeded'}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            return {'status': 'unavailable', 'error': type(exc).__name__ + ': ' + str(exc)[:160]}

    def cleanup_job_copy(self, cycle, source, result):
        """Ask Engram to clean only a terminal job's exact run-owned staging.

        Engram's supported endpoint removes a job's staging directory. It does
        NOT delete copies it has organized into its library; report those as
        residual rather than manipulating Engram's library from UARM.
        """
        if not isinstance(result, dict) or result.get('status') not in ('complete', 'unresolved'):
            return {'status': 'blocked', 'reason': 'no terminal Engram result'}
        job = result.get('job', {})
        expected = f'/staging/uarm-{cycle}-source-{source}'
        if (job.get('state') not in ('completed', 'failed') or
                result.get('staging_path') != expected or
                type(result.get('job_id')) is not int or
                Path(result.get('staged_copy', '')).parent != self.staging / Path(expected).name or
                (job.get('staging_path') is not None and job['staging_path'] != expected) or
                any(t.get('job_id') not in (None, result['job_id']) or
                    t.get('organized_from') != expected + '/' + Path(result['staged_copy']).name
                    for t in result.get('titles', []) if isinstance(t, dict))):
            return {'status': 'blocked', 'reason': 'Engram staging ownership not established'}
        try:
            response = self.request('DELETE', f'/api/staging/job/{result["job_id"]}')
            if response.get('deleted') is True or response.get('reason') == 'Staging directory already removed':
                return {'status': 'cleaned', 'response': response,
                        'organized_residual': [t.get('organized_to') for t in result.get('titles', [])
                                               if isinstance(t, dict) and t.get('organized_to')]}
            return {'status': 'residual', 'response': response}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            return {'status': 'residual', 'error': type(exc).__name__}



TERMINAL = ('completed', 'failed')
PRIVACY_FLAGS = ('enable_fingerprint_contributions', 'discdb_contributions_enabled',
                 'fingerprint_disclosure_accepted')


def hint_folder(series, season):
    """Folder name Engram's import scanner reads as show (and season), e.g. "Show Season 1"."""
    name = ''.join(ch if ch.isprintable() and ch not in '/\\' else ' ' for ch in str(series or ''))
    name = ' '.join(name.split())[:120].strip(' .')
    if not name:
        return None
    return f'{name} Season {season}' if type(season) is int and 0 <= season <= 99 else name


def episode_code(value):
    """Engram's "S01E16" -> (1, 16); anything else -> None."""
    if not isinstance(value, str) or not value.startswith('S') or 'E' not in value:
        return None
    try:
        season, number = (int(x) for x in value[1:].split('E', 1))
    except ValueError:
        return None
    return season, number


class EngramVerifier(EngramClient):
    """AILA-378: one operator-requested, read-only episode check of a finished file.

    The verified file is COPIED into a run-owned folder under the isolated staging
    root, laid out as ``<stage>/<Series Season N>/<file>`` so Engram receives the
    series and season UARM already knows. Engram imports it with
    ``destination_mode: in_place``: anything it organizes stays inside the stage
    folder, which UARM deletes afterwards. Organized paths outside the stage are
    reported as leftovers, never removed by UARM. The result never publishes.
    """

    def verify_copy(self, original, *, sha256, size, stage_name, series=None, season=None):
        original = Path(original)
        stage = self.staging / stage_name
        result = {'status': 'unavailable', 'stage': str(stage), 'job_id': None}
        if (not stage_name.startswith('uarm-') or '/' in stage_name or self.staging.is_symlink() or
                not self.staging.is_dir() or stage.exists() or stage.is_symlink()):
            return {**result, 'reason': 'staging location unsafe or already used'}
        if (original.is_symlink() or not original.is_file() or original.suffix.lower() != '.mkv' or
                not isinstance(sha256, str) or type(size) is not int or original.stat().st_size != size):
            return {**result, 'reason': 'source file missing or differs from its verified size'}
        folder = hint_folder(series, season) or 'uarm-unidentified'
        try:
            config = self.request('GET', '/api/config')
            if not isinstance(config, dict) or any(config.get(f) is not False for f in PRIVACY_FLAGS):
                return {**result, 'reason': 'Engram privacy settings not verified disabled'}
            result['tmdb_configured'] = config.get('tmdb_configured') is True
            stage.mkdir()
            result['owned'] = True  # Only a stage this call created is ever deleted.
            (stage / folder).mkdir()
            copy = stage / folder / original.name
            digest = hashlib.sha256()
            with original.open('rb') as src, copy.open('xb') as out:
                for block in iter(lambda: src.read(4 * 1024 * 1024), b''):
                    out.write(block)
                    digest.update(block)
            if digest.hexdigest() != sha256 or copy.stat().st_size != size:
                return {**result, 'reason': 'staged copy differs from verified original'}
            # Re-check immediately before the import: the copy may have taken minutes.
            config = self.request('GET', '/api/config')
            if not isinstance(config, dict) or any(config.get(f) is not False for f in PRIVACY_FLAGS):
                return {**result, 'reason': 'Engram privacy settings changed during staging'}
            inside = f'/staging/{stage_name}/{folder}/{original.name}'
            started = self.request('POST', '/api/import/start',
                                   {'path': inside, 'destination_mode': 'in_place'})
            jobs = started.get('job_ids') if isinstance(started, dict) else None
            if not isinstance(jobs, list) or len(jobs) != 1 or type(jobs[0]) is not int:
                blocked = started.get('blocked') if isinstance(started, dict) else None
                return {**result, 'reason': 'Engram did not create exactly one import job',
                        'blocked': blocked if isinstance(blocked, list) else None}
            job_id = result['job_id'] = jobs[0]
            deadline = time.monotonic() + self.max_wait
            job = {}
            while True:
                job = self.request('GET', f'/api/jobs/{job_id}')
                state = job.get('state') if isinstance(job, dict) else None
                if state in TERMINAL or state == 'review_needed' or time.monotonic() >= deadline:
                    break
                self.pause(self.poll_seconds)
            titles = self.request('GET', f'/api/jobs/{job_id}/titles')
            return {**result, **self.interpret(job, titles, original.name, stage_name)}
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            return {**result, 'reason': type(exc).__name__ + ': ' + str(exc)[:160]}

    @staticmethod
    def interpret(job, titles, filename, stage_name):
        job = job if isinstance(job, dict) else {}
        titles = [t for t in titles if isinstance(t, dict)] if isinstance(titles, list) else []
        own = [t for t in titles if filename in (Path(t.get('organized_from') or '').name,
                                                 Path(t.get('output_filename') or '').name)]
        outcome = {'job_state': job.get('state'), 'tmdb_name': job.get('tmdb_name'),
                   'tmdb_id': job.get('tmdb_id'), 'detected_title': job.get('detected_title'),
                   'detected_season': job.get('detected_season'),
                   'organized_to': [t['organized_to'] for t in titles if isinstance(t.get('organized_to'), str)]}
        outcome['leftovers'] = [p for p in outcome['organized_to']
                                if not p.startswith(f'/staging/{stage_name}/')]
        reason = job.get('error_message') or job.get('review_reason') or job.get('tmdb_degraded_reason')
        if len(own) != 1:
            return {**outcome, 'status': 'no_match',
                    'reason': reason or f'Engram reported {len(own)} titles for the staged file'}
        title = own[0]
        code = episode_code(title.get('matched_episode'))
        details = {}
        try:
            parsed = json.loads(title.get('match_details') or '{}')
            if isinstance(parsed, dict):
                details = {k: parsed.get(k) for k in ('vote_count', 'target_votes', 'matches_found',
                                                       'matches_rejected', 'reference_count', 'numbering_scheme')}
                details['runner_ups'] = [r.get('episode') for r in parsed.get('runner_ups') or []
                                         if isinstance(r, dict)][:5]
        except (ValueError, TypeError):
            pass
        confidence = title.get('match_confidence')
        outcome.update({'match_source': title.get('match_source'), 'details': details,
                        'confidence': confidence if isinstance(confidence, (int, float)) else None})
        if code is None or title.get('is_extra') is True:
            return {**outcome, 'status': 'no_match',
                    'reason': reason or ('Engram classified the file as an extra' if title.get('is_extra')
                                         else 'Engram returned no episode for the file')}
        return {**outcome, 'status': 'matched', 'season': code[0], 'episode': code[1],
                'code': title['matched_episode']}

    def discard(self, result):
        """End the Engram job and delete UARM's own stage folder; list what remains."""
        stage = Path(result.get('stage') or '')
        report = {'leftovers': list(result.get('leftovers') or [])}
        job_id = result.get('job_id')
        if type(job_id) is int:
            try:
                job = self.request('GET', f'/api/jobs/{job_id}')
                cancelled = isinstance(job, dict) and job.get('state') not in TERMINAL
                if cancelled:
                    self.request('POST', f'/api/jobs/{job_id}/cancel', {})
                self.request('DELETE', f'/api/staging/job/{job_id}')
                if cancelled:
                    # A job UARM had to cancel is only noise in the operator's Engram
                    # job list; clearing moves it to Engram's history.
                    self.request('DELETE', f'/api/jobs/{job_id}')
                    report['engram_job_cleared'] = True
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
                report['engram_cleanup_error'] = type(exc).__name__
        if (result.get('owned') is True and stage.parent == self.staging and
                stage.name.startswith('uarm-') and not stage.is_symlink()):
            import shutil
            shutil.rmtree(stage, ignore_errors=True)
        report['stage_removed'] = result.get('owned') is True and not stage.exists()
        if result.get('owned') is not True:
            report['status'] = 'nothing_staged' if not report['leftovers'] else 'residual'
            return report
        report['status'] = 'cleaned' if report['stage_removed'] and not report['leftovers'] else 'residual'
        return report
