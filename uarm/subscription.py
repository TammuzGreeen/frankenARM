"""Opt-in photograph recognition through already signed-in, tool-disabled CLIs.

Never imports credentials or resumes a conversation. CLI errors are deliberately
generic: stderr and authentication metadata must not become cycle evidence.
"""
import base64
import hashlib
import json
import os
import selectors
import shutil
import signal
import subprocess
import tempfile
import time
from contextlib import nullcontext
from pathlib import Path

from .vision import PROMPT, recover, schema


def executable(config, provider):
    name = config.claude_executable if provider == 'claude-code' else config.opencode_executable
    found = shutil.which(name)
    if not found and name in ('claude', 'opencode'):
        candidate = Path.home() / ('.local/bin/claude' if name == 'claude' else '.opencode/bin/opencode')
        found = str(candidate) if candidate.is_file() and os.access(candidate, os.X_OK) else None
    if not found:
        raise ValueError('subscription CLI unavailable; configure its executable path')
    return found


def run_bounded(argv, *, cwd, stdin, timeout, environ, before_start=None):
    """Bound wall time and stdout; kill only this newly created process group."""
    with tempfile.TemporaryFile(dir=cwd) as input_file:
        input_file.write(stdin)
        input_file.seek(0)
        # Freeze the actual invocation passed to Popen, then validate at its
        # boundary, after stdin/photo/prompt preparation has finished.
        argv, environ = list(argv), dict(environ)
        if before_start is not None:
            before_start(argv=argv, cwd=cwd, environ=environ)
        with subprocess.Popen(argv, cwd=cwd, env=environ, stdin=input_file,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              start_new_session=True) as process:
            output = bytearray()
            deadline = time.monotonic() + timeout
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stdout, selectors.EVENT_READ)
                    while True:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0 or not selector.select(remaining):
                            raise OSError('subscription CLI timed out; remote completion unknown')
                        chunk = os.read(process.stdout.fileno(), 65536)
                        if not chunk:
                            break
                        output.extend(chunk)
                        if len(output) > 1024 * 1024:
                            raise ValueError('oversized subscription CLI response')
                try:
                    code = process.wait(timeout=max(.01, deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    raise OSError('subscription CLI timed out; remote completion unknown') from None
                if code:
                    raise ValueError('subscription CLI failed; check sign-in, model access and CLI version')
                return output.decode('utf-8')
            finally:
                # The process group was created above, never inherited from the
                # appliance, Multica daemon or another interactive CLI session.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()


def parse_response(provider, text):
    events = [json.loads(line) for line in text.splitlines() if line.strip()]
    if any(not isinstance(event, dict) for event in events):
        raise ValueError('invalid subscription CLI response')
    if provider == 'claude-code':
        results = [event for event in events if event.get('type') == 'result']
        if len(results) != 1 or results[0].get('is_error') or results[0].get('subtype') != 'success':
            raise ValueError('incomplete subscription response')
        raw = results[0].get('result')
    else:
        if any(event.get('type') == 'error' for event in events):
            raise ValueError('subscription request failed')
        completed = [event for event in events if event.get('type') == 'step_finish']
        if len(completed) != 1 or completed[0].get('part', {}).get('reason') != 'stop':
            raise ValueError('incomplete subscription response')
        raw = ''.join(event.get('part', {}).get('text', '') for event in events
                      if event.get('type') == 'text')
    if not isinstance(raw, str) or not raw.strip() or len(raw.encode()) > 262144:
        raise ValueError('invalid subscription model response')
    return raw


def observe_subscription(config, provider, model, images, *, timeout, prompt=None):
    if provider not in ('claude-code', 'opencode') or not model or model.startswith('-'):
        raise ValueError('invalid subscription selection')
    if provider == 'opencode' and not model.startswith('openai/'):
        raise ValueError('OpenCode recognition requires an explicit OpenAI model')
    if provider == 'opencode':
        from .opencode_isolation import qualified_request
        # All qualification and source checks precede any photograph/prompt access.
        with qualified_request(config, timeout=timeout) as launch:
            return _observe(config, provider, model, images, timeout=timeout,
                            prompt=prompt, launch=launch)
    return _observe(config, provider, model, images, timeout=timeout, prompt=prompt)


def _observe(config, provider, model, images, *, timeout, prompt=None, launch=None):
    frames, digests = [], []
    for image in images[:3]:
        path = Path(image)
        if (path.is_symlink() or not path.is_file() or path.suffix.lower() not in ('.jpg', '.jpeg')
                or not 100 <= path.stat().st_size <= config.image_max_bytes):
            raise ValueError('unsafe subscription photograph')
        data = path.read_bytes()
        if not 100 <= len(data) <= config.image_max_bytes:
            raise ValueError('unsafe subscription photograph')
        frames.append(data)
        digests.append(hashlib.sha256(data).hexdigest())
    if not frames:
        raise ValueError('no usable subscription photograph')
    if prompt is None:
        prompt = PROMPT
        path = config.path('prompt_file')
        if path:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 16384:
                raise ValueError('unsafe local prompt file')
            prompt = path.read_text()
    prompt += '\nReturn one JSON object only. Schema: ' + json.dumps(schema())
    # Keep normal HOME so the installed clients manage their own existing sign-in.
    # Do not forward API-key overrides, relay endpoints or parent agent/session
    # variables. This does not read or copy any credential file.
    env = {key: value for key, value in os.environ.items()
           if key in ('HOME', 'PATH', 'LANG', 'LC_ALL', 'TZ', 'XDG_CONFIG_HOME',
                      'XDG_DATA_HOME', 'XDG_STATE_HOME', 'XDG_CACHE_HOME')}
    started = time.monotonic()
    program = launch['program'] if launch else executable(config, provider)
    if launch:
        env = launch['env']
    root = config.path('state') / 'recognition-cli'
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or root.stat().st_mode & 0o077:
        raise ValueError('subscription working storage must be private')
    directory_context = (nullcontext(str(launch['work'])) if launch else
                         tempfile.TemporaryDirectory(dir=root, prefix='request-'))
    with directory_context as directory:
        work = Path(directory)
        if launch:
            argv = [program, '--standalone', 'run', '--format', 'json',
                    '--agent', 'uarm-recognition', '--model', model, '--archived']
            for index, frame in enumerate(frames):
                photo = work / f'photo-{index}.jpg'
                photo.write_bytes(frame)
                argv.extend(['--file', str(photo)])
            stdin = prompt.encode()
        else:
            argv = [program, '-p', '--safe-mode', '--tools', '', '--disallowedTools', '*',
                    '--strict-mcp-config', '--mcp-config', '{"mcpServers":{}}',
                    '--settings', '{"disableAllHooks":true}', '--setting-sources', '',
                    '--no-session-persistence', '--no-chrome', '--max-turns', '1',
                    '--model', model, '--input-format', 'stream-json',
                    '--output-format', 'stream-json', '--verbose']
            content = [{'type': 'text', 'text': prompt}] + [
                {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/jpeg',
                 'data': base64.b64encode(frame).decode('ascii')}} for frame in frames]
            stdin = (json.dumps({'type': 'user', 'message': {'role': 'user', 'content': content}})
                     + '\n').encode()
        raw = parse_response(provider, run_bounded(
            argv, cwd=work, stdin=stdin, timeout=timeout, environ=env,
            **({'before_start': launch['before_start']} if launch else {})))
    fields, method = recover(raw)
    return {'model': model, 'provider': provider, 'fields': fields, 'raw': raw,
            'parse_method': method, 'image_sha256': digests, 'prompt': prompt,
            **({'client_version': launch['version'], 'client_sha256': launch['binary_sha256']}
               if launch else {}),
            'latency_seconds': round(time.monotonic() - started, 2)}
