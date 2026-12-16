"""On-demand identity fallback (AILA-396; formerly the "third engine").

Runs only when UARM's evidence cannot settle an identity. Blind first: the
photograph and the drive's physical constraints only, saved before any other
evidence is disclosed. Then the competing evidence is shown and the engine
reconciles field by field. UARM's deterministic rules decide; no voting.
"""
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
            from .vision import observe
            # Room for 20000 characters of prior claims; Ollama truncates silently.
            return observe(config.ollama_url, config.third_model, photos,
                           timeout=config.third_timeout, prompt=prompt,
                           max_image_bytes=config.image_max_bytes,
                           options={'num_ctx': max(config.model_context, 16384)})['raw']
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

    def verify(self, store, cycle, observations, photos, *, constraints=None, evidence=None,
               history=None, **_legacy):
        constraints = constraints or {}
        blind = self._attempt(PROMPT + '\nAuthoritative physical constraints from the optical drive '
                              '(not an identity): ' + json.dumps(constraints, default=str)[:2000] +
                              '\nIdentify the visible disc evidence independently. JSON only.', photos)
        blind = {**blind, 'constraints': constraints}
        store.record(cycle, 'third_blind', blind)  # Persist before any evidence disclosure.
        if blind.get('error'):
            return {'status': 'unavailable', 'reason': blind['error'], 'blind': blind,
                    'model': self.config.third_model, 'provider': self.config.third_provider}
        primary = [{'fields': o.get('fields'), 'raw': str(o.get('raw') or '')[:4000]}
                   for o in observations[:1] if isinstance(o, dict)]
        context = {'your_blind_answer': blind.get('fields'), 'primary_recognition': primary,
                   'evidence': evidence or {}, 'earlier_cycle': history}
        prompt = (PROMPT + '\nYou answered blind first (your_blind_answer). Now compare it with the '
                  'other evidence field by field: primary photo recognition (stage A/B), OCR text, '
                  'disc metadata, masterlist and Engram content matches. Do not agree merely because '
                  'a claim was supplied. Keep a field only if visible evidence or a specific content '
                  'match establishes it; otherwise leave it null. Return the JSON fields plus a '
                  '"reasoning" string (at least 24 characters) naming the specific evidence for each '
                  'decisive field.\n' + json.dumps(context, default=str)[:20000])
        final = self._attempt(prompt, photos)
        store.record(cycle, 'third_adjudication', final)
        base = {'blind': blind, 'adjudication': final, 'model': self.config.third_model,
                'provider': self.config.third_provider}
        if final.get('error') or not final.get('fields'):
            return {**base, 'status': 'blind_only', 'fields': {},
                    'reason': 'reconciliation unavailable; blind findings only'}
        try:
            reasoning = json.loads(final['raw']).get('reasoning')
        except (ValueError, TypeError, AttributeError):
            reasoning = None
        if not isinstance(reasoning, str) or len(reasoning.strip()) < 24:
            return {**base, 'status': 'blind_only', 'fields': {},
                    'reason': 'no explicit visible-evidence explanation'}
        return {**base, 'status': 'resolved', 'fields': final['fields'], 'reasoning': reasoning,
                'image_sha256': [hashlib.sha256(Path(photo).read_bytes()).hexdigest()
                                 for photo in photos]}
