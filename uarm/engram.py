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

