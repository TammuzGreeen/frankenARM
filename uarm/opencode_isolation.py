"""Host-qualified OpenCode 2.4.1 launch contract, checked before photo access.

The binary and one audited, plugin-free ancestor config are pinned. A change to
either requires repeating the local marker/prompt qualification, not auto-trust.
No credentials are read or copied here; OpenCode retains its own data directory.
"""
import hashlib
import json
import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

VERSION = 'opencode v2.4.1'
BINARY_SHA256 = 'ec93043f18f8a6b4d8e71ec9260e292ba6f91b66b142782135d40f0b58b0c152'
PROJECT_CONFIG_SHA256 = '2e37174abb9893756aa141db7da32a7b5b88357db5731e92bb8e63503c0c36c5'
ERROR = 'OpenCode isolation unqualified: select claude-code or ollama; '


def fail(reason):
    raise ValueError(ERROR + reason)


def digest(path):
    result = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            result.update(chunk)
    return result.hexdigest()


def present(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        fail('cannot inspect possible configuration source')
    return True


def audit_sources(cwd):
    """Do not start even debug config while an unaudited plugin source exists."""
    if sys.platform != 'linux':
        fail('only the qualified Linux host contract is supported')
    for path in (Path('/etc/opencode'), Path('/etc/xdg/opencode')):
        if present(path):
            fail('system/managed OpenCode configuration exists; remove it from this runner or requalify')
    audited = Path(__file__).resolve().parents[1] / '.opencode' / 'opencode.jsonc'
    for parent in (cwd, *cwd.parents):
        private = parent / '.opencode'
        if private.is_symlink():
            fail('symlinked ancestor .opencode directory')
        for name in ('plugins', 'plugin'):
            if present(private / name):
                fail('unmanaged ancestor plugin directory')
        for path in (parent / 'opencode.json', parent / 'opencode.jsonc',
                     private / 'opencode.json', private / 'opencode.jsonc'):
            if not present(path):
                continue
            if (path != audited or path.is_symlink() or not path.is_file() or
                    digest(path) != PROJECT_CONFIG_SHA256):
                fail('unexpected ancestor configuration; audit it and repeat marker qualification')


def settings():
    return {
        'snapshots': False,
        'policies': [
            {'action': 'tool.use', 'resource': '*', 'effect': 'deny'},
            {'action': 'provider.use', 'resource': '*', 'effect': 'deny'},
            {'action': 'provider.use', 'resource': 'openai', 'effect': 'allow'},
        ],
        'agents': {'uarm-recognition': {
            'mode': 'primary', 'steps': 1,
            'system': 'Identify only the attached media evidence. Return JSON. Never use tools.',
            'permissions': [{'action': '*', 'resource': '*', 'effect': 'deny'}],
        }},
    }


def environment(work, config_file):
    # No parent OPENCODE_*, relay, API-key, session or config-directory overrides.
    env = {key: value for key, value in os.environ.items()
           if key in ('HOME', 'PATH', 'LANG', 'LC_ALL', 'TZ', 'XDG_DATA_HOME')}
    env.update({
        'OPENCODE_DISABLE_PROJECT_CONFIG': '1',
        'OPENCODE_DISABLE_CLAUDE_CODE': '1',
        'OPENCODE_DISABLE_CLAUDE_CODE_PROMPT': '1',
        'OPENCODE_DISABLE_AUTOUPDATE': '1',
        'OPENCODE_CONFIG': str(config_file),
        'XDG_CONFIG_HOME': str(work / 'empty-config'),
        'XDG_STATE_HOME': str(work / 'client-state'),
        'XDG_CACHE_HOME': str(work / 'client-cache'),
    })
    return env


def verify_sources(raw, work, config_file, expected):
    try:
        sources = json.loads(raw)
    except (ValueError, TypeError):
        fail('invalid debug config response')
    expected_sources = [
        {'type': 'directory', 'path': str(work / 'empty-config' / 'opencode')},
        {'type': 'document', 'path': str(config_file), 'info': expected},
    ]
    if sources != expected_sources:
        fail('unexpected config sources or effective settings; no photos were read')
    verify_empty_config(work)


def verify_empty_config(work):
    directory = work / 'empty-config'
    if directory.is_symlink() or not directory.is_dir():
        fail('redirected config directory changed')
    if any(path.is_symlink() or not path.is_dir() for path in directory.rglob('*')):
        fail('redirected config directory is no longer empty')


@contextmanager
def qualified_request(config, *, timeout):
    from .subscription import executable, run_bounded
    program = Path(executable(config, 'opencode')).resolve()
    # Hash is tested before ANY invocation, including --version and debug config.
    if not program.is_file() or digest(program) != BINARY_SHA256:
        fail('unqualified client binary/version; repeat the credential-free marker checks')
    root = config.path('state') / 'recognition-cli'
    audit_sources(root)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or root.stat().st_mode & 0o077:
        fail('request storage must be private')
    with tempfile.TemporaryDirectory(dir=root, prefix='isolated-') as name:
        work = Path(name)
        expected = settings()
        config_file = work / 'recognition.json'
        config_text = json.dumps(expected)
        config_file.write_text(config_text)
        (work / 'empty-config').mkdir()
        env = environment(work, config_file)
        audit_sources(work)
        if run_bounded([str(program), '--version'], cwd=work, stdin=b'',
                       timeout=timeout, environ=env).strip() != VERSION:
            fail('client version differs from the qualified version')
        raw = run_bounded([str(program), '--standalone', 'debug', 'config'],
                          cwd=work, stdin=b'', timeout=timeout, environ=env)
        verify_sources(raw, work, config_file, expected)
        audit_sources(work)
        # Capture trusted values, not the mutable launch record handed to photo
        # preparation. This guard runs again inside run_bounded immediately before
        # Popen, not merely before yielding to the caller.
        verified_env = dict(env)
        def before_start(*, argv, cwd, environ):
            if not argv or argv[0] != str(program) or Path(cwd) != work or environ != verified_env:
                fail('recognition invocation differs from the verified launcher')
            audit_sources(work)
            verify_empty_config(work)
            if (program.is_symlink() or not program.is_file() or digest(program) != BINARY_SHA256 or
                    config_file.is_symlink() or not config_file.is_file() or
                    config_file.read_text() != config_text):
                fail('verified executable or recognition settings changed before launch')
        before_start(argv=[str(program)], cwd=work, environ=env)
        yield {'program': str(program), 'work': work, 'env': env,
               'version': VERSION, 'binary_sha256': BINARY_SHA256,
               'before_start': before_start}
