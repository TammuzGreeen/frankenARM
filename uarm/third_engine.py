"""Configurable external third vision engine; blind answer is always saved first."""
import base64
import hashlib
import json
import time
import urllib.request
from pathlib import Path

from .vision import PROMPT, recover


class ThirdEngine:
    def __init__(self, config, *, request=None, pause=time.sleep):
        self.config, self.request, self.pause = config, request or self._request, pause

    def _request(self, prompt, photos):
        config = self.config
        if config.third_provider in ('claude-code', 'opencode'):
            from .subscription import observe_subscription
            return observe_subscription(config, config.third_provider, config.third_model,
                                        photos, timeout=config.third_timeout, prompt=prompt)['raw']
        if config.third_provider == 'ollama':
            from tempfile import NamedTemporaryFile
            from .vision import observe
            with NamedTemporaryFile(mode='w', dir=config.path('state'), suffix='.txt') as file:
                file.write(prompt)
                file.flush()
                return observe(config.ollama_url, config.third_model, photos,
                               timeout=config.third_timeout, prompt_file=file.name,
                               max_image_bytes=config.image_max_bytes)['raw']
        key = config.path('third_api_key_file')
        if key is None or key.is_symlink() or not key.is_file() or key.stat().st_mode & 0o077:
            raise ValueError('third-engine private credential unavailable')
        images = []
        for image in photos[:2]:
            path = Path(image)
            if path.is_symlink() or not path.is_file() or path.stat().st_size > config.image_max_bytes:
                raise ValueError('unsafe third-engine image')
            images.append({'type': 'image_url', 'image_url': {
                'url': 'data:image/jpeg;base64,' + base64.b64encode(path.read_bytes()).decode()}})
        body = json.dumps({'model': config.third_model, 'temperature': 0,
            'messages': [{'role':'user', 'content': [
                {'type':'text', 'text':prompt}, *images]}]}).encode()
        req = urllib.request.Request(config.third_url, body, {
            'Content-Type': 'application/json', 'Authorization': 'Bearer ' + key.read_text().strip()})
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                raise ValueError('external engine redirected')
        with urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect).open(
                req, timeout=config.third_timeout) as response:
            raw = response.read(262145)
        if len(raw) > 262144:
            raise ValueError('oversized third-engine response')
        return json.loads(raw)['choices'][0]['message']['content']

    def _attempt(self, prompt, photos):
        if self.config.third_provider == 'none':
            return {'error': 'third engine not configured'}
        for count in range(self.config.third_retries + 1):
            try:
                raw = self.request(prompt, photos)
                fields, method = recover(raw)
                return {'model': self.config.third_model, 'provider': self.config.third_provider, 'fields': fields,
                        'raw': raw, 'parse_method': method, 'attempts': count + 1}
            except (OSError, ValueError, KeyError, IndexError) as exc:
                error = type(exc).__name__ + ': ' + str(exc)[:120]
                if count < self.config.third_retries:
                    self.pause(min(2 ** count, 4))
        return {'error': error, 'attempts': self.config.third_retries + 1}

    def verify(self, store, cycle, observations, photos, *, contradiction=False, history=None):
        blind = self._attempt(PROMPT + '\nIdentify visible disc evidence independently. JSON only.', photos)
        store.record(cycle, 'third_blind', blind)  # Persist before any prior evidence disclosure.
        if blind.get('error'):
            return {'status': 'unavailable', 'blind': blind}
        previous = [o.get('fields', {}) for o in observations[:2] if isinstance(o, dict)]
        if contradiction or history:
            def differs(candidate):
                return any(key in candidate and key in blind['fields'] and
                    candidate[key] != blind['fields'][key] for key in ('series','season','disc',
                        'episodes','title','album','artist','book','author'))
            if len(previous) == 2 and all(differs(candidate) for candidate in previous):
                return {'status': 'unresolved', 'reason': 'blind answer differs from both',
                        'blind': blind}
        context = {'current': observations, 'previous': history}
        prompt = (PROMPT + '\nReview the following prior claims only now. Explain the visible '
                  'evidence supporting each decisive field and explicitly reject contradictory '
                  'claims. Return JSON fields and a reasoning string (minimum 24 characters) '
                  'naming specific photographed text or markings.\n' + json.dumps(context, default=str)[:20000])
        final = self._attempt(prompt, photos)
        store.record(cycle, 'third_adjudication', final)
        if final.get('error') or not final.get('fields'):
            return {'status': 'unavailable', 'blind': blind, 'adjudication': final}
        if any(key in blind['fields'] and key in final['fields'] and
               blind['fields'][key] != final['fields'][key] for key in
               ('series','season','disc','episodes','title','album','book','author')):
            return {'status': 'unresolved', 'reason': 'blind and adjudication disagree',
                    'blind': blind, 'adjudication': final}
        try:
            reasoning = json.loads(final['raw']).get('reasoning')
        except (ValueError, TypeError, AttributeError):
            reasoning = None
        if not isinstance(reasoning, str) or len(reasoning.strip()) < 24:
            return {'status': 'unresolved', 'reason': 'no explicit visible-evidence explanation',
                    'blind': blind, 'adjudication': final}
        return {'status': 'resolved', 'fields': final['fields'],
                'image_sha256': [hashlib.sha256(Path(photo).read_bytes()).hexdigest()
                                 for photo in photos], 'reasoning': reasoning,
                'blind': blind, 'adjudication': final}
