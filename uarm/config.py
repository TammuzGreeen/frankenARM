"""Central UARM deployment configuration; never includes secrets in diagnostics.

The private .env is read by the application at runtime, not copied into images.
Environment variables override the file (Compose uses env_file for containers).
"""
import argparse
import ipaddress
import os
import re
import shutil
import stat
import urllib.request
import warnings
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit


class ConfigurationError(ValueError):
    pass


# (type, safe default). Blank means an optional value until the feature is on.
FIELDS = {
    'UARM_ENV_FILE': ('path', '.env'),
    'UARM_MODE': ('choice:simulation,production', 'production'),
    'UARM_STATE': ('path', './state'),
    'UARM_WEB_HOST': ('text', '127.0.0.1'),
    'UARM_WEB_PORT': ('port', '18736'),
    'UARM_WEB_AUTH_USER': ('text', 'uarm'),
    'UARM_WEB_PASSWORD_FILE': ('path', ''),
    'UARM_LOG_LEVEL': ('choice:DEBUG,INFO,WARNING,ERROR', 'INFO'),
    'UARM_REQUEST_TIMEOUT': ('positive', '20'),
    'UARM_RETRY_LIMIT': ('nonnegative', '0'),
    'UARM_HARDWARE_ENABLED': ('bool', '0'),
    'UARM_TRAY_AUTO': ('bool', '1'),
    'UARM_DRIVE': ('device', ''),
    'UARM_DRIVE_SERIAL': ('text', ''),
    'UARM_GENERIC': ('device', ''),
    'UARM_CAMERA': ('device', ''),
    'UARM_CAMERA_ROTATION': ('choice:0,180', '0'),
    'UARM_CAMERA_ROI': ('roi', '0,0,1,1'),
    'UARM_CAMERA_WIDTH': ('positive', '3840'),
    'UARM_CAMERA_HEIGHT': ('positive', '2160'),
    'UARM_CAMERA_FPS': ('positive', '15'),
    'UARM_CAMERA_INPUT_FORMAT': ('choice:mjpeg,yuyv422', 'mjpeg'),
    'UARM_CAMERA_SETTLE_SECONDS': ('nonnegative', '5'),
    'UARM_CAMERA_CALIBRATION_TIMEOUT': ('positive', '60'),
    'UARM_CAMERA_STABLE_SAMPLES': ('positive', '3'),
    'UARM_DRIVE_OWNERSHIP': ('choice:host-sudo-fuser', 'host-sudo-fuser'),
    'UARM_TRAY_SAMPLES': ('positive', '3'),
    'UARM_POLL_SECONDS': ('positive', '2'),
    'UARM_MAX_JOBS': ('positive', '1'),
    'UARM_MAKEMKV_PATH': ('path', ''),
    'UARM_MAKEMKV_RUNTIME': ('choice:host,bookworm-container', 'host'),
    'UARM_MAKEMKV_IMAGE': ('text', 'uarm-rip-test:bookworm'),
    'UARM_MAKEMKV_NETWORK': ('choice:none,bridge', 'none'),
    'UARM_MAKEMKV_INSTALL': ('path', ''),
    'UARM_MAKEMKV_SETTINGS': ('path', ''),
    'UARM_MAKEMKV_HOME': ('path', ''),
    'UARM_MAKEMKV_SCAN_TIMEOUT': ('positive', '1200'),
    'UARM_FORMAT_RETRIES': ('nonnegative', '1'),
    'UARM_MAKEMKV_EXTRACT_TIMEOUT': ('positive', '21600'),
    'UARM_DISC_READ_TIMEOUT': ('positive', '14400'),
    'UARM_VIDEO_READ_SPEED': ('nonnegative', '0'),
    'UARM_CD_READ_SPEED': ('nonnegative', '0'),
    'UARM_MAKEMKV_CACHE': ('nonnegative', '1'),
    'UARM_VIDEO_MIN_LENGTH': ('nonnegative', '0'),
    'UARM_VIDEO_SELECTION': ('choice:all', 'all'),
    'UARM_PUBLICATION_MAPPING': ('choice:source-order,strict', 'strict'),
    'UARM_PRESENTATION_VERIFY_TIMEOUT': ('positive', '7200'),
    'UARM_PRESENTATION_VERIFY_THREADS': ('positive', '2'),
    'UARM_CD_DISC_ID': ('command', 'cd-discid'),
    'UARM_CD_PARANOIA': ('command', 'cdparanoia'),
    'UARM_FLAC': ('command', 'flac'),
    'UARM_AUDIO_VERIFY': ('bool', '1'),
    'UARM_AUDIO_TRACKS': ('choice:all', 'all'),
    'UARM_AUDIO_TEMP': ('path', ''),
    'UARM_OLLAMA_URL': ('url', ''),
    'UARM_OLLAMA_UPSTREAM': ('url', ''),
    'UARM_OLLAMA_DOCKER_NETWORK': ('text', ''),
    'UARM_OLLAMA_BRIDGE_PORT': ('port', '18738'),
    'UARM_OLLAMA_BRIDGE_TIMEOUT': ('positive', '1200'),
    'UARM_VERIFY_ENABLED': ('bool', '0'),
    'UARM_VERIFY_MODEL': ('text', ''),
    'UARM_VISION_MODEL_1': ('text', ''),
    'UARM_VISION_MODEL_2': ('text', ''),
    'UARM_ENGINE_1_PROVIDER': ('choice:ollama,claude-code,opencode', 'ollama'),
    'UARM_ENGINE_2_PROVIDER': ('choice:ollama,claude-code,opencode', 'ollama'),
    'UARM_ENGINE_1_MODEL': ('text', ''),
    'UARM_ENGINE_2_MODEL': ('text', ''),
    'UARM_ENGINE_3_PROVIDER': ('choice:,none,openai-compatible,ollama,claude-code,opencode', ''),
    'UARM_ENGINE_3_MODEL': ('text', ''),
    'UARM_CLAUDE_EXECUTABLE': ('command', 'claude'),
    'UARM_OPENCODE_EXECUTABLE': ('command', 'opencode'),
    'UARM_RECOGNITION_PROFILE': ('choice:custom,current-nuc,gpu-performance,gpu-qwen-alternative', 'custom'),
    'UARM_ENGINE_1_PIPELINE': ('choice:multimodal,workflow-e,ocr,ocr-text,ocr-multimodal,glm-ocr-multimodal', 'multimodal'),
    # Model roles (AILA-396). primary_recognition is the one local engine;
    # ocr_enrichment is Workflow E stage B; engram_evidence is UARM_ENGRAM_ENABLED;
    # identity_fallback is the on-demand stronger engine (formerly "third").
    'UARM_PRIMARY_RECOGNITION_MODEL': ('text', ''),
    'UARM_PRIMARY_THINKING': ('bool', '1'),
    'UARM_OCR_ENRICHMENT': ('bool', '1'),
    'UARM_IDENTITY_FALLBACK_PROVIDER': ('choice:,none,openai-compatible,ollama,claude-code,opencode', ''),
    'UARM_IDENTITY_FALLBACK_MODEL': ('text', ''),
    'UARM_IDENTITY_FALLBACK_URL': ('endpoint', ''),
    'UARM_IDENTITY_FALLBACK_API_KEY_FILE': ('path', ''),
    'UARM_ENGRAM_MAPPING_THRESHOLD': ('fraction', '0.85'),
    'UARM_OCR_MODEL': ('text', 'glm-ocr:q8_0'),
    'UARM_RECOGNITION_SEQUENTIAL': ('bool', '1'),
    'UARM_MODEL_THREADS': ('positive', '4'),
    'UARM_MODEL_GPU_LAYERS': ('nonnegative', '0'),
    'UARM_MODEL_CONTEXT': ('positive', '4096'),
    'UARM_MODEL_PREDICT': ('positive', '1536'),
    'UARM_SALVAGE_PARTIAL': ('bool', '0'),
    'UARM_MODEL_IMAGES': ('positive', '2'),
    'UARM_MODEL_KEEP_ALIVE': ('nonnegative', '0'),
    'UARM_OCR_EXECUTABLE': ('command', 'tesseract'),
    'UARM_OCR_TIMEOUT': ('positive', '30'),
    'UARM_ENGINE_RETRIES': ('nonnegative', '1'),
    'UARM_THIRD_PROVIDER': ('choice:none,openai-compatible,ollama,claude-code,opencode', 'none'),
    'UARM_THIRD_URL': ('endpoint', ''),
    'UARM_THIRD_MODEL': ('text', ''),
    'UARM_THIRD_API_KEY_FILE': ('path', ''),
    'UARM_THIRD_RETRIES': ('nonnegative', '2'),
    'UARM_THIRD_TIMEOUT': ('positive', '90'),
    'UARM_MODEL_TIMEOUT': ('positive', '90'),
    'UARM_IMAGE_MAX_BYTES': ('positive', '8388608'),
    'UARM_PROMPT_FILE': ('path', ''),
    'UARM_RECOGNITION_THRESHOLD': ('positive', '14'),
    'UARM_MASTERLIST_DIR': ('path', ''),
    'UARM_METADATA_PROVIDER': ('choice:local,none,musicbrainz', 'local'),
    'UARM_ENGRAM_ENABLED': ('bool', '1'),
    'UARM_ENGRAM_VERIFY': ('bool', '0'),
    'UARM_ENGRAM_URL': ('url', 'http://127.0.0.1:18737'),
    'UARM_ENGRAM_STAGING': ('path', ''),
    'UARM_ENGRAM_TIMEOUT': ('positive', '1800'),
    'UARM_ENGRAM_POLL_SECONDS': ('positive', '2'),
    'UARM_ENGRAM_AUTH_FILE': ('path', ''),
    'UARM_ENGRAM_AUDIO': ('bool', '0'),
    'UARM_ENGRAM_PRIVACY_REQUIRED': ('bool', '1'),
    'UARM_DETENTION_DIR': ('path', ''),
    'UARM_LIBRARY_DIR': ('path', ''),
    'UARM_TEMP_DIR': ('path', ''),
    'UARM_MIN_FREE_GB': ('positive', '50'),
    'UARM_REPORT_RETENTION_DAYS': ('nonnegative', '0'),
    'UARM_ENGRAM_BIND': ('text', '127.0.0.1'),
    'UARM_ENGRAM_PORT': ('port', '18737'),
    'UARM_CONTAINER_UID': ('positive', '1000'),
    'UARM_CONTAINER_GID': ('positive', '1000'),
}


def parse_env(path):
    path = Path(path)
    if path.is_symlink():
        raise ConfigurationError('unsafe .env file')
    if not path.exists():
        return {}
    if not path.is_file():
        raise ConfigurationError('unsafe .env file')
    result = {}
    for line_number, line in enumerate(path.read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        match = re.fullmatch(r'(UARM_[A-Z0-9_]+)\s*=\s*(.*)', line)
        if not match:
            raise ConfigurationError(f'invalid .env syntax at line {line_number}')
        key, value = match.groups()
        if key not in FIELDS or key in result:
            raise ConfigurationError(f'unknown or repeated configuration name at line {line_number}')
        if value.startswith(('"', "'")):
            if len(value) < 2 or value[-1] != value[0]:
                raise ConfigurationError(f'invalid .env quoting at line {line_number}')
            value = value[1:-1]
        elif '#' in value:
            value = value.split('#', 1)[0].rstrip()
        result[key] = value
    return result


def _convert(key, kind, value):
    try:
        if kind == 'bool':
            if value not in ('0', '1', 'true', 'false'):
                raise ValueError()
            return value in ('1', 'true')
        if kind == 'fraction':
            number = float(value)
            if not 0 < number <= 1:
                raise ValueError()
            return number
        if kind in ('positive', 'nonnegative', 'port'):
            number = int(value)
            if number < (0 if kind == 'nonnegative' else 1) or (kind == 'port' and number > 65535):
                raise ValueError()
            return number
        if kind.startswith('choice:') and value not in kind[7:].split(','):
            raise ValueError()
        if kind == 'device' and value and (not value.startswith('/dev/') or '..' in Path(value).parts):
            raise ValueError()
        if kind == 'roi':
            x1, y1, x2, y2 = (float(part) for part in value.split(','))
            if not (0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1):
                raise ValueError()
            return ','.join(str(x) for x in (x1, y1, x2, y2))
        if kind == 'url' and value:
            parsed = urlsplit(value)
            if (parsed.scheme != 'http' or not parsed.hostname or not parsed.port or
                    parsed.username or parsed.password or parsed.path not in ('', '/') or
                    parsed.query or parsed.fragment):
                raise ValueError()
        if kind == 'endpoint' and value:
            parsed = urlsplit(value)
            if (parsed.scheme not in ('https', 'http') or not parsed.hostname or
                    parsed.username or parsed.password or parsed.query or parsed.fragment or
                    (parsed.scheme == 'http' and parsed.hostname not in ('127.0.0.1', '::1'))):
                raise ValueError()
        if kind in ('text', 'command', 'path') and ('\n' in value or '\x00' in value):
            raise ValueError()
        return value
    except (ValueError, TypeError) as exc:
        raise ConfigurationError(f'invalid {key} ({kind}); value omitted') from exc


@dataclass(frozen=True)
class Config:
    values: dict

    def __getattr__(self, name):
        key = 'UARM_' + name.upper()
        if key not in self.values:
            raise AttributeError(name)
        return self.values[key]

    def path(self, name):
        raw = self.values['UARM_' + name.upper()]
        return Path(raw).expanduser().resolve() if raw else None

    def validate(self, *, hardware=False):
        v = self.values
        root = self.path('state')
        if v['UARM_ENGRAM_BIND'] not in ('127.0.0.1', '::1'):
            raise ConfigurationError('Engram bind must be loopback-only')
        if v['UARM_WEB_HOST'] in ('0.0.0.0', '::', ''):
            raise ConfigurationError('UARM_WEB_HOST requires an explicit non-wildcard interface')
        if v['UARM_ENGRAM_AUTH_FILE']:
            raise ConfigurationError('Engram authentication interface not verified; auth file unsupported')
        if v['UARM_RETRY_LIMIT']:
            raise ConfigurationError('retries disabled until single-attempt custody can be verified')
        if v['UARM_ENGINE_RETRIES'] > 3 or v['UARM_THIRD_RETRIES'] > 3:
            raise ConfigurationError('recognition retries must remain bounded')
        if v['UARM_PRESENTATION_VERIFY_THREADS'] > 8 or v['UARM_PRESENTATION_VERIFY_TIMEOUT'] > 21600:
            raise ConfigurationError('presentation verification limits exceed bounded CPU/deadline budget')
        if v['UARM_FORMAT_RETRIES'] > 2:
            raise ConfigurationError('format scans must remain bounded')
        if v['UARM_THIRD_PROVIDER'] == 'openai-compatible' and (
                not v['UARM_THIRD_MODEL'] or not v['UARM_THIRD_URL'] or
                not v['UARM_THIRD_API_KEY_FILE']):
            raise ConfigurationError('third engine needs model, HTTPS endpoint and private credential file')
        if v['UARM_THIRD_PROVIDER'] != 'none' and not v['UARM_THIRD_MODEL']:
            raise ConfigurationError('third engine needs a model')
        if v['UARM_THIRD_PROVIDER'] == 'ollama' and not v['UARM_OLLAMA_URL']:
            raise ConfigurationError('local third engine needs an Ollama URL')
        if v['UARM_ENGINE_1_PROVIDER'] != 'ollama' and v['UARM_ENGINE_1_PIPELINE'] != 'multimodal':
            raise ConfigurationError('subscription Engine 1 requires multimodal; OCR pipelines stay local')
        for i in (1, 3):
            provider, model = v[f'UARM_ENGINE_{i}_PROVIDER'], v[f'UARM_ENGINE_{i}_MODEL']
            if provider != 'none' and provider != 'ollama' and not model:
                raise ConfigurationError(f'Engine {i} needs an explicit model')
            if provider == 'opencode' and not model.startswith('openai/'):
                raise ConfigurationError('OpenCode model must use openai/model[#variant]')
        for name in ('temp_dir', 'audio_temp'):
            if self.path(name):
                raise ConfigurationError('separate ' + name + ' not supported; configure UARM_STATE instead')
        for name in ('detention_dir', 'library_dir'):
            path = self.path(name)
            raw_path = Path(v['UARM_' + name.upper()]) if path else None
            if path and (not raw_path.is_absolute() or
                         any(parent.is_symlink() for parent in (raw_path, *raw_path.parents)) or
                         path == root):
                raise ConfigurationError('unsafe ' + name + ' path')
        detention, library = self.path('detention_dir'), self.path('library_dir')
        if detention and library and (detention == library or
                detention.is_relative_to(library) or library.is_relative_to(detention)):
            raise ConfigurationError('detention and publication roots must be separate')
        if v['UARM_MODE'] == 'production' and v['UARM_HARDWARE_ENABLED'] and (
                not detention or not library):
            raise ConfigurationError('production requires explicit detention and publication roots')
        if detention and library and detention.is_dir() and library.is_dir():
            if detention.stat().st_dev != library.stat().st_dev:
                raise ConfigurationError('publication requires detention and library on one filesystem')
        if self.path('makemkv_home') and not self.path('makemkv_home').is_relative_to(root / 'private'):
            raise ConfigurationError('MakeMKV HOME must remain under private UARM state')
        if v['UARM_MAX_JOBS'] != 1:
            raise ConfigurationError('UARM_MAX_JOBS must be 1 for a single optical drive')
        if (not 640 <= v['UARM_CAMERA_WIDTH'] <= 4096 or
                not 480 <= v['UARM_CAMERA_HEIGHT'] <= 2160 or
                v['UARM_CAMERA_WIDTH'] % 2 or v['UARM_CAMERA_HEIGHT'] % 2 or
                not 1 <= v['UARM_CAMERA_FPS'] <= 30):
            raise ConfigurationError('camera capture dimensions or frame rate invalid')
        if v['UARM_ENGRAM_AUDIO']:
            raise ConfigurationError('Engram audio import is not supported by this adapter')
        if not v['UARM_AUDIO_VERIFY']:
            raise ConfigurationError('audio verification cannot be disabled')
        if v['UARM_MAKEMKV_INSTALL'] and v['UARM_MAKEMKV_PATH'] and (
                not self.path('makemkv_path').is_relative_to(self.path('makemkv_install'))):
            raise ConfigurationError('MakeMKV executable must be inside configured private installation')
        if v['UARM_ENGRAM_ENABLED'] and (not v['UARM_ENGRAM_URL'] or not v['UARM_ENGRAM_STAGING']
                                         or not v['UARM_ENGRAM_PRIVACY_REQUIRED']):
            raise ConfigurationError('Engram requires endpoint, isolated staging and privacy checks')
        if v['UARM_ENGRAM_VERIFY'] and (not v['UARM_ENGRAM_URL'] or not v['UARM_ENGRAM_STAGING']
                                        or not v['UARM_ENGRAM_PRIVACY_REQUIRED']):
            raise ConfigurationError('Engram verification requires endpoint, isolated staging and privacy checks')
        if v['UARM_ENGRAM_VERIFY'] and urlsplit(v['UARM_ENGRAM_URL']).hostname not in ('127.0.0.1', '::1'):
            raise ConfigurationError('Engram must be loopback-only')
        if v['UARM_ENGRAM_ENABLED'] and urlsplit(v['UARM_ENGRAM_URL']).hostname not in ('127.0.0.1', '::1'):
            raise ConfigurationError('Engram must be loopback-only')
        if v['UARM_OLLAMA_UPSTREAM'] and v['UARM_OLLAMA_BRIDGE_TIMEOUT'] <= v['UARM_MODEL_TIMEOUT']:
            raise ConfigurationError('UARM_OLLAMA_BRIDGE_TIMEOUT must exceed the model timeout')
        if v['UARM_VERIFY_ENABLED'] and (not v['UARM_VERIFY_MODEL'] or not v['UARM_OLLAMA_URL']):
            raise ConfigurationError('local verification needs a model and an Ollama URL')
        configured = v['UARM_OLLAMA_URL'] or v['UARM_ENGINE_1_PROVIDER'] != 'ollama'
        if configured and not v['UARM_VISION_MODEL_1']:
            raise ConfigurationError('recognition requires a configured primary model')
        if v['UARM_ENGINE_1_PIPELINE'] == 'workflow-e' and v['UARM_OCR_ENRICHMENT'] and not v['UARM_OCR_MODEL']:
            raise ConfigurationError('Workflow E OCR enrichment needs UARM_OCR_MODEL')
        if v['UARM_OLLAMA_URL']:
            host = urlsplit(v['UARM_OLLAMA_URL']).hostname
            try:
                ip = ipaddress.ip_address(host)
                local = ip.is_loopback or ip.is_private
            except ValueError:
                local = host == 'ollama'
            if not local:
                raise ConfigurationError('Ollama URL must use a verified local address')
        if hardware or v['UARM_HARDWARE_ENABLED']:
            required = ('UARM_DRIVE', 'UARM_GENERIC', 'UARM_CAMERA', 'UARM_VISION_MODEL_1')
            if v['UARM_ENGINE_1_PROVIDER'] == 'ollama' or v['UARM_THIRD_PROVIDER'] == 'ollama':
                required += ('UARM_OLLAMA_URL',)
            missing = [key for key in required if not v[key]]
            if not v['UARM_HARDWARE_ENABLED']:
                missing.insert(0, 'UARM_HARDWARE_ENABLED')
            if missing:
                raise ConfigurationError('hardware prerequisites missing: ' + ', '.join(missing))
        return self


# The routine second local engine was removed in AILA-396 (one primary engine
# plus on-demand fallbacks). Its keys are still parsed so old .env files load.
ENGINE_2_KEYS = ('UARM_VISION_MODEL_2', 'UARM_ENGINE_2_PROVIDER', 'UARM_ENGINE_2_MODEL')


def deprecated(source, profile_values=()):
    """Warnings for obsolete Engine 2 keys an operator set explicitly."""
    found = [key for key in ENGINE_2_KEYS if source.get(key) and key not in profile_values
             and not (key == 'UARM_ENGINE_2_PROVIDER' and source[key] == 'ollama')]
    return tuple(f'{key} is deprecated and ignored: Engine 2 no longer runs. The on-demand '
                 'stronger engine is UARM_IDENTITY_FALLBACK_PROVIDER/MODEL.' for key in found)


def load(path=None, *, environ=None, hardware=False, validate=True):
    file_values = parse_env(path or os.environ.get('UARM_ENV_FILE', '.env'))
    source = {**file_values, **{k: value for k, value in (os.environ if environ is None else environ).items()
                              if k in FIELDS}}
    profile = source.get('UARM_RECOGNITION_PROFILE', 'custom')
    profile_values = {}
    if profile != 'custom':
        import json
        profiles = json.loads(Path(__file__).with_name('recognition_profiles.json').read_text())
        if profile not in profiles:
            raise ConfigurationError('unknown recognition profile')
        profile_values = profiles[profile]
        source = {**profile_values, **source}
    values = {key: _convert(key, kind, source.get(key, default))
              for key, (kind, default) in FIELDS.items()}
    # Match the isolated Compose staging mount, including host and /state runners.
    # An explicit empty path still fails validation when Engram is enabled.
    if 'UARM_ENGRAM_STAGING' not in source:
        values['UARM_ENGRAM_STAGING'] = str(
            Path(values['UARM_STATE']).expanduser().resolve() / 'engram' / 'staging')
    # Role names (AILA-396) override the older engine names they replace.
    if values['UARM_PRIMARY_RECOGNITION_MODEL']:
        values['UARM_ENGINE_1_MODEL'] = values['UARM_PRIMARY_RECOGNITION_MODEL']
    if values['UARM_IDENTITY_FALLBACK_MODEL']:
        values['UARM_ENGINE_3_MODEL'] = values['UARM_IDENTITY_FALLBACK_MODEL']
    if values['UARM_IDENTITY_FALLBACK_PROVIDER']:
        values['UARM_ENGINE_3_PROVIDER'] = values['UARM_IDENTITY_FALLBACK_PROVIDER']
    for role, legacy in (('URL', 'THIRD_URL'), ('API_KEY_FILE', 'THIRD_API_KEY_FILE')):
        if values['UARM_IDENTITY_FALLBACK_' + role]:
            values['UARM_' + legacy] = values['UARM_IDENTITY_FALLBACK_' + role]
    # New names override legacy/profile names only for the selected engine.
    for engine, legacy in ((1, 'VISION_MODEL_1'), (2, 'VISION_MODEL_2'), (3, 'THIRD_MODEL')):
        if values[f'UARM_ENGINE_{engine}_MODEL']:
            values['UARM_' + legacy] = values[f'UARM_ENGINE_{engine}_MODEL']
        values[f'UARM_ENGINE_{engine}_MODEL'] = values['UARM_' + legacy]
    if values['UARM_ENGINE_3_PROVIDER']:
        values['UARM_THIRD_PROVIDER'] = values['UARM_ENGINE_3_PROVIDER']
    values['UARM_ENGINE_3_PROVIDER'] = values['UARM_THIRD_PROVIDER']
    values['UARM_PRIMARY_RECOGNITION_MODEL'] = values['UARM_VISION_MODEL_1']
    values['UARM_IDENTITY_FALLBACK_PROVIDER'] = values['UARM_THIRD_PROVIDER']
    values['UARM_IDENTITY_FALLBACK_MODEL'] = values['UARM_THIRD_MODEL']
    values['UARM_DEPRECATED'] = deprecated(source, profile_values)
    for message in values['UARM_DEPRECATED']:
        warnings.warn(message, DeprecationWarning, stacklevel=2)
    config = Config(values)
    return config.validate(hardware=hardware) if validate else config


def preflight(config, *, check_hardware=False, check_models=False):
    """Read-only checks; never opens optical or camera devices or calls Docker."""
    findings = []
    def item(name, okay, correction):
        findings.append({'check': name, 'ok': bool(okay), 'correction': '' if okay else correction})
    root = config.path('state')
    item('state storage', root.is_dir() and shutil.disk_usage(root).free >= config.min_free_gb * 1024**3
         if root.is_dir() else False, 'create a private state directory with sufficient free space')
    if check_hardware:
        for key, kind in (('drive', stat.S_ISBLK), ('generic', stat.S_ISCHR), ('camera', stat.S_ISCHR)):
            path = config.path(key)
            try:
                valid = path is not None and not path.is_symlink() and kind(path.lstat().st_mode)
            except OSError:
                valid = False
            item(key + ' device', valid, 'set UARM_' + key.upper() + ' to the qualified device node')
            if valid:
                item(key + ' permissions', os.access(path, os.R_OK),
                     'grant the runner read access to this specific device')
        try:
            from .hardware import qualify_drive, owner_free
            qualify_drive(config.drive, config.generic)
            item('optical identity and exclusive ownership', True, '')
            socket = root / 'camera-preview.sock'
            if socket.is_symlink() or not socket.is_socket():
                owner_free((config.camera,))
                item('camera exclusive ownership', True, '')
            else:
                item('shared host camera socket', True, '')
        except (OSError, ValueError, RuntimeError):
            item('device ownership and identity', False,
                 'verify matching /dev nodes, host PID namespace, sudo -n fuser and no other owner')
        item('MakeMKV executable', bool(config.path('makemkv_path') and
             config.path('makemkv_path').is_file()), 'configure a private, installed MakeMKV executable')
        item('dedicated MakeMKV settings', bool(config.path('makemkv_settings') and
              config.path('makemkv_settings').is_file() and
              not config.path('makemkv_settings').stat().st_mode & 0o077),
              'initialize a runner-owned private settings file (0600)')
        for name, label in (('detention_dir', 'production detention'),
                            ('library_dir', 'production publication')):
            directory = config.path(name)
            item(label, bool(directory and directory.is_dir() and not directory.is_symlink() and
                             os.access(directory, os.W_OK | os.X_OK)),
                 'configure an existing runner-writable private production media directory')
        detention, library = config.path('detention_dir'), config.path('library_dir')
        item('same-filesystem exclusive publication',
             bool(detention and library and detention.is_dir() and library.is_dir() and
                  detention.stat().st_dev == library.stat().st_dev),
             'place detention and publication on the same filesystem for exclusive hardlink release')
    if check_models:
        url = config.ollama_url
        local_models = {getattr(config, f'engine_{i}_model') for i in (1, 3)
                        if getattr(config, f'engine_{i}_provider') == 'ollama'}
        if config.engine_1_pipeline == 'glm-ocr-multimodal' or (
                config.engine_1_pipeline == 'workflow-e' and config.ocr_enrichment):
            local_models.add(config.ocr_model)
        for provider in {config.engine_1_provider, config.third_provider}:
            if provider == 'opencode':
                from .opencode_isolation import qualified_request
                try:
                    with qualified_request(config, timeout=config.request_timeout):
                        item('opencode recognition isolation (sign-in not tested)', True, '')
                except (OSError, ValueError) as exc:
                    item('opencode recognition isolation (sign-in not tested)', False, str(exc))
                continue
            if provider == 'claude-code':
                from .subscription import executable
                try:
                    executable(config, provider)
                    item(provider + ' executable (sign-in not tested)', True, '')
                except ValueError:
                    item(provider + ' executable (sign-in not tested)', False,
                         'install the CLI for the runner and configure its executable path')
        if local_models:
            try:
                parsed = urlsplit(url)
                if parsed.hostname != 'ollama':
                    ip = ipaddress.ip_address(parsed.hostname)
                    if not ip.is_loopback and not ip.is_private:
                        raise ValueError('not local')
                with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                        url.rstrip('/') + '/api/tags', timeout=config.request_timeout) as response:
                    import json
                    names = {model['name'] for model in json.load(response)['models']}
                item('both Ollama models', local_models <= names,
                     'pull the configured local models on the local Ollama service')
            except (OSError, ValueError, TypeError, KeyError):
                item('both Ollama models', False, 'verify the local Ollama URL and installed models')
        if config.engram_enabled or config.engram_verify:
            staging = config.path('engram_staging')
            item('Engram staging permissions',
                 bool(staging and staging.is_dir() and not staging.is_symlink() and
                      staging.is_relative_to(root / 'engram') and
                      os.access(staging, os.W_OK | os.X_OK)),
                 'grant this runner write/traverse access only to the isolated Engram staging directory')
            try:
                import json
                url = config.engram_url.rstrip('/') + '/api/config'
                with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                        url, timeout=config.request_timeout) as response:
                    settings = json.load(response)
                flags = ('enable_fingerprint_contributions', 'discdb_contributions_enabled',
                         'fingerprint_disclosure_accepted')
                item('Engram privacy', all(settings.get(key) is False for key in flags),
                     'disable all three contribution/disclosure settings in isolated Engram')
            except (OSError, ValueError, TypeError, KeyError):
                item('Engram privacy', False, 'start isolated Engram and verify its private loopback API')
    return findings


def init_makemkv_settings(config):
    """Create an empty, private key/settings destination; never accept a key on argv."""
    settings = config.path('makemkv_settings')
    if (settings is None or settings.parent != config.path('state') / 'private' or settings.is_symlink() or
            settings.parent.is_symlink()):
        raise ConfigurationError('settings destination must be under private UARM state')
    settings.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        descriptor = os.open(settings, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError as exc:
        raise ConfigurationError('settings already exist; left unchanged') from exc
    os.close(descriptor)
    return settings


def main():
    parser = argparse.ArgumentParser(description='UARM configuration and read-only preflight')
    parser.add_argument('command', choices=('validate', 'preflight', 'init-makemkv',
                                            'import-makemkv-keys'))
    parser.add_argument('--env-file', default=None)
    parser.add_argument('--file', default=None,
                        help='import-makemkv-keys: _private_data.tar from a desktop MakeMKV data folder')
    parser.add_argument('--hardware', action='store_true')
    parser.add_argument('--models', action='store_true')
    args = parser.parse_args()
    try:
        config = load(args.env_file, hardware=args.hardware,
                      validate=args.command not in ('init-makemkv', 'import-makemkv-keys'))
        if args.command == 'import-makemkv-keys':
            from .makemkv_keys import KeyImportError, import_archive
            if not args.file:
                parser.exit(2, 'Key import blocked: --file is required\n')
            home = config.path('makemkv_home') or config.path('state') / 'private' / 'makemkv-home'
            try:
                result = import_archive(args.file, home)
            except (KeyImportError, OSError, RuntimeError) as exc:
                parser.exit(2, f'Key import blocked: {exc}\n')
            print(f"MakeMKV hashed-key archive installed ({result['hashed_keys']} key files, 0600)."
                  + (f" Previous archive kept as {Path(result['backup']).name}." if result['backup'] else ''))
            return
        if args.command == 'init-makemkv':
            init_makemkv_settings(config)
            print('Private empty MakeMKV settings initialized (0600); enter a licensed key locally.')
            return
        results = preflight(config, check_hardware=args.hardware, check_models=args.models) if args.command == 'preflight' else []
        for result in results:
            print(('PASS' if result['ok'] else 'BLOCKED') + ': ' + result['check'] +
                  (': ' + result['correction'] if result['correction'] else ''))
        if any(not r['ok'] for r in results):
            parser.exit(1)
        print('Configuration validated; no hardware opened.')
    except ConfigurationError as exc:
        parser.exit(2, f'Configuration blocked: {exc}\n')


if __name__ == '__main__':
    main()
