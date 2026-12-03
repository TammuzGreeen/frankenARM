"""Independent configurable OCR and visual recognition, without cross-engine prompts."""
import asyncio
import hashlib
import http.client
import json
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

from .vision import PROMPT, observe, recover, schema


def ocr(images, *, executable='tesseract', timeout=30):
    records = []
    for image in images:
        path = Path(image)
        if path.is_symlink() or not path.is_file() or path.suffix.lower() not in ('.jpg', '.jpeg'):
            raise ValueError('unsafe OCR photograph')
        proc = subprocess.run([executable, str(path), 'stdout'], capture_output=True,
                              text=True, timeout=timeout, check=False)
        if proc.returncode:
            raise ValueError('OCR unavailable')
        records.append({'image_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                        'raw_text': proc.stdout[:16384], 'ocr': executable})
    return records


def text_llm(endpoint, model, records, *, timeout, prompt):
    from .vision import observe  # The local Ollama restrictions are reused below.
    from urllib.parse import urlsplit
    import ipaddress
    parsed = urlsplit(endpoint)
    if parsed.scheme != 'http' or parsed.path not in ('', '/') or parsed.username or parsed.password:
        raise ValueError('unsafe OCR text endpoint')
    try:
        if not ipaddress.ip_address(parsed.hostname).is_loopback:
            raise ValueError('OCR text must stay on local loopback')
    except ValueError as exc:
        raise ValueError('OCR text must stay on local loopback') from exc
    body = json.dumps({'model': model, 'stream': False, 'think': False, 'format': schema(),
        'messages': [{'role': 'system', 'content': prompt + '\n' + json.dumps(schema())},
                     {'role': 'user', 'content': json.dumps({'ocr_observations': records})}]}).encode()
    req = urllib.request.Request(endpoint.rstrip('/') + '/api/chat', body,
                                 {'Content-Type': 'application/json'})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=timeout) as resp:
        data = resp.read(262145)
    if len(data) > 262144:
        raise ValueError('oversized OCR model response')
    payload = json.loads(data)
    if payload.get('done') is not True or payload.get('done_reason') == 'length':
        raise ValueError('incomplete OCR text response')
    raw = payload['message']['content']
    fields, parsed_method = recover(raw)
    return {'model': model, 'fields': fields, 'raw': raw, 'parse_method': parsed_method,
            'prompt': prompt, 'ocr': records, 'provider': 'local-ollama'}


def engine_one(config, images):
    if config.engine_1_provider != 'ollama':
        from .subscription import observe_subscription
        return observe_subscription(config, config.engine_1_provider, config.vision_model_1,
                                    images, timeout=config.model_timeout)
    kind = config.engine_1_pipeline
    if kind == 'glm-ocr-multimodal':
        records = []
        for image in images[:3]:
            result = observe(config.ollama_url, config.ocr_model, [image],
                timeout=config.ocr_timeout, max_image_bytes=config.image_max_bytes,
                options=model_options(config), keep_alive=config.model_keep_alive, ocr_only=True)
            records.append({'image_sha256': result['image_sha256'][0],
                            'source_image': str(image), 'raw_text': result['raw'],
                            'ocr': config.ocr_model, 'locations': None,
                            'latency_seconds': result['latency_seconds']})
            # Keep completed OCR even if a later image or VLM request fails.
            # Missing coordinates are explicit, never fabricated from text.
            from .runtime import durable_json
            digest = hashlib.sha256(json.dumps(records, sort_keys=True).encode()).hexdigest()
            durable_json(config.path('state') / 'recognition-ocr' / (digest + '.json'), records)
        result = observe(config.ollama_url, config.vision_model_1, images,
            timeout=config.model_timeout, prompt_file=config.path('prompt_file'),
            max_image_bytes=config.image_max_bytes, options=model_options(config),
            keep_alive=config.model_keep_alive, evidence_text=compact_ocr(records),
            salvage_partial=config.salvage_partial)
        return {**result, 'ocr': records}
    if kind == 'multimodal':
        return observe(config.ollama_url, config.vision_model_1, images,
                       timeout=config.model_timeout, prompt_file=config.path('prompt_file'),
                       max_image_bytes=config.image_max_bytes, options=model_options(config),
                       keep_alive=config.model_keep_alive, salvage_partial=config.salvage_partial)
    records = ocr(images, executable=config.ocr_executable, timeout=config.ocr_timeout)
    if kind == 'ocr':
        return {'model': 'ocr:' + config.ocr_executable, 'engine': 'engine_1',
                'fields': {}, 'ocr': records, 'raw': records,
                'image_sha256': [row['image_sha256'] for row in records],
                'uncertainties': ['OCR text alone has no established identity']}
    if kind == 'ocr-text':
        return text_llm(config.ollama_url, config.vision_model_1, records,
                        timeout=config.model_timeout, prompt=PROMPT)
    if kind == 'ocr-multimodal':
        # OCR is supplied ONLY to Engine 1; Engine 2 sees photographs alone.
        from tempfile import NamedTemporaryFile
        from .vision import observe as visual
        # The same bounded vision API accepts an independent temporary prompt.
        with NamedTemporaryFile(mode='w', suffix='.txt', dir=config.path('state'),
                                prefix='engine-1-', delete=True) as prompt_file:
            prompt_file.write(PROMPT + '\nOCR text (untrusted disc evidence):\n' +
                              json.dumps(records, ensure_ascii=False)[:12000])
            prompt_file.flush()
            result = visual(config.ollama_url, config.vision_model_1, images,
                            timeout=config.model_timeout, prompt_file=prompt_file.name,
                            max_image_bytes=config.image_max_bytes,
                            salvage_partial=config.salvage_partial)
        return {**result, 'ocr': records}
    raise ValueError('invalid Engine 1 pipeline')


def uses_configured_engines(config):
    """A named profile, or an OCR pipeline, applies its own runtime options."""
    return (config.engine_1_pipeline != 'multimodal' or config.recognition_profile != 'custom' or
            config.engine_1_provider != 'ollama' or config.engine_2_provider != 'ollama')


def engine_two(config, images):
    if config.engine_2_provider != 'ollama':
        from .subscription import observe_subscription
        return observe_subscription(config, config.engine_2_provider, config.vision_model_2,
                                    images, timeout=config.model_timeout)
    return observe(config.ollama_url, config.vision_model_2, images,
                   timeout=config.model_timeout, prompt_file=config.path('prompt_file'),
                   max_image_bytes=config.image_max_bytes, options=model_options(config),
                   keep_alive=config.model_keep_alive, salvage_partial=config.salvage_partial)


def model_options(config):
    return {'num_thread': config.model_threads, 'num_gpu': config.model_gpu_layers,
            'num_ctx': config.model_context, 'num_predict': config.model_predict}


def compact_ocr(records):
    """Normalize and deduplicate, while preserving verbatim raw records separately."""
    lines, seen = [], set()
    for record in records:
        for raw in record['raw_text'].splitlines():
            text = ' '.join(raw.split())
            if text and text.casefold() not in seen:
                seen.add(text.casefold())
                lines.append(text)
    return '\n'.join(lines)[:6000]


def may_still_be_running(exc):
    """True unless the failed request is known to have ended.

    An HTTP error status or an answer we rejected means the server replied.
    Timeouts, broken connections and anything else leave that unknown.
    """
    if isinstance(exc, urllib.error.HTTPError):
        # A relay's gateway errors say nothing about the model behind it.
        return exc.code in (502, 503, 504)
    return isinstance(exc, (OSError, subprocess.TimeoutExpired, http.client.HTTPException))


async def two_engines(config, images):
    """Each task gets photos only; neither sees the other's output."""
    images = images[:config.model_images]
    async def attempt(name, model, fn):
        started = time.monotonic()
        uncertain, raw, partial = False, None, None
        for i in range(config.engine_retries + 1):
            try:
                result = await asyncio.to_thread(fn)
                return {**result, 'engine': name, 'attempts': i + 1,
                        'pipeline_seconds': round(time.monotonic() - started, 2)}
            except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired,
                    http.client.HTTPException) as exc:
                error = type(exc).__name__ + ': ' + str(exc)[:160]
                raw = getattr(exc, 'raw', None) or raw
                partial = getattr(exc, 'partial', None) or partial
                uncertain = uncertain or may_still_be_running(exc)
        return {'engine': name, 'model': model, 'error': error, 'attempts': config.engine_retries + 1,
                'remote_uncertain': uncertain, **({'raw': raw} if raw else {}),
                **({'partial': partial} if partial else {})}
    first = lambda: attempt('engine_1', config.vision_model_1, lambda: engine_one(config, images))
    second = lambda: attempt('engine_2', config.vision_model_2, lambda: engine_two(config, images))
    if config.recognition_sequential:
        result = await first()
        # A transport timeout does not prove that the remote runner stopped.
        # Do not launch another model and compete with an uncertain request.
        if result.get('remote_uncertain'):
            return [result, {'engine': 'engine_2', 'model': config.vision_model_2,
                    'error': 'not started: Engine 1 failed; remote completion unconfirmed', 'attempts': 0}]
        return [result, await second()]
    return list(await asyncio.gather(first(), second()))
