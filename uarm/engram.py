"""Engram v0.44 staging import: finalized, verified COPY only.

Never mounts or gives Engram the original detention tree, disc, or drive.
Engram job fields are diagnostic unless an independently supported source match
can be attributed to the exact staged copy; no values are invented.
"""
import hashlib
import json
import os
import re
import stat
import time
import urllib.request
from pathlib import Path
from pathlib import PurePosixPath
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
        candidate = store.path.parent.name
        run_id = (candidate if store.path.parent.parent.name == 'runs' and
                  re.fullmatch(r'[0-9a-f]{32}', candidate) else None)
        stage = self.staging / ('uarm-' + (run_id + '-' if run_id else '') +
                                 f'{cycle}-source-{source}')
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
                               'run_id': run_id,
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
        run_id = result.get('run_id')
        if run_id is not None and (not isinstance(run_id, str) or not re.fullmatch(r'[0-9a-f]{32}', run_id)):
            return {'status': 'blocked', 'reason': 'invalid benchmark run ID'}
        expected = '/staging/uarm-' + (run_id + '-' if run_id else '') + f'{cycle}-source-{source}'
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

    def cleanup_organized(self, cycle, source, result, entry):
        """Remove only a verified, single-file, run-scoped copy in isolated mounts.

        Old /config/engram library paths and unproven copies are never eligible.
        No directory is removed and Engram's own media is never searched.
        """
        blocked = {'status': 'blocked', 'reason': 'organized output ownership not established'}
        if not isinstance(result, dict) or not isinstance(entry, dict):
            return blocked
        run_id = result.get('run_id')
        if (not isinstance(run_id, str) or not re.fullmatch(r'[0-9a-f]{32}', run_id) or
                result.get('status') != 'complete' or result.get('job', {}).get('state') != 'completed' or
                type(result.get('job_id')) is not int or entry.get('source_id') != source or
                entry.get('sha256') != result.get('staged_sha256') or
                not isinstance(entry.get('sha256'), str) or len(entry['sha256']) != 64 or
                not isinstance(entry.get('bytes'), int) or entry['bytes'] <= 0 or
                not re.fullmatch(r'[0-9a-f]{32}', cycle)):
            return blocked
        expected = f'/staging/uarm-{run_id}-{cycle}-source-{source}'
        copy = self.staging / expected.removeprefix('/staging/') / f'DETAINED_{cycle}_source{source}.mkv'
        original = (self.staging.parent.parent / 'benchmark' / 'runs' / run_id /
                    'detention' / cycle / f'source-{source}' / copy.name)
        if entry.get('path') != str(original):
            return blocked
        titles = result.get('titles')
        if (result.get('staging_path') != expected or result.get('staged_copy') != str(copy) or
                not isinstance(titles, list) or len(titles) != 1 or not isinstance(titles[0], dict) or
                titles[0].get('job_id') != result['job_id'] or
                titles[0].get('organized_from') != expected + '/' + copy.name or
                titles[0].get('state') != 'completed'):
            return blocked
        title = titles[0]
        target = title.get('organized_to')
        if not isinstance(target, str) or title.get('file_size_bytes') != entry['bytes']:
            return blocked
        try:
            config = self.request('GET', '/api/config')
            if (config.get('library_movies_path') != '/media/movies' or
                    config.get('library_tv_path') != '/media/tv'):
                return blocked
            upstream = PurePosixPath(target)
            if upstream.parts[:3] not in (('/', 'media', 'movies'), ('/', 'media', 'tv')) or '..' in upstream.parts or len(upstream.parts) < 5:
                return blocked
            base = self.staging.parent / 'library' / upstream.parts[2]
            path = base.joinpath(*upstream.parts[3:])
            if (base.is_symlink() or not base.is_dir() or
                    any(parent.is_symlink() for parent in (path, *path.parents) if parent == base or base in parent.parents) or
                    path.suffix.lower() != '.mkv'):
                return blocked
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != entry['bytes']):
                return blocked
            digest = hashlib.sha256()
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            with os.fdopen(fd, 'rb') as media:
                opened = os.fstat(media.fileno())
                if (opened.st_dev, opened.st_ino, opened.st_size) != (info.st_dev, info.st_ino, info.st_size):
                    return blocked
                for chunk in iter(lambda: media.read(1024 * 1024), b''):
                    digest.update(chunk)
            if digest.hexdigest() != entry['sha256']:
                return blocked
            latest = path.lstat()
            if (latest.st_dev, latest.st_ino, latest.st_size) != (info.st_dev, info.st_ino, info.st_size):
                return blocked
            path.unlink()
            return {'status': 'cleaned', 'path': target, 'sha256': entry['sha256'],
                    'run_id': run_id, 'job_id': result['job_id']}
        except (OSError, ValueError, TypeError, KeyError):
            return blocked
