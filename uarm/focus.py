"""Host-only V4L2 focus configuration; no camera device in the Web process."""
import json
import re
import subprocess
from pathlib import Path


def paths(root):
    folder = Path(root) / 'benchmark-v3-webcam' / 'camera-calibration'
    return folder / 'focus.json', folder / 'focus-previous.json', folder / 'optimal.json'


def controls(device):
    result = subprocess.run(['v4l2-ctl', '--device=' + device, '--list-ctrls-menus'],
                            capture_output=True, text=True, check=True, timeout=8)
    found = {}
    for line in result.stdout.splitlines():
        match = re.match(r'^\s*(\w+)\s+0x[0-9a-f]+\s+\((\w+)\)\s*:\s*(.*)$', line)
        if match:
            attrs = dict((key, int(value)) for key, value in
                         re.findall(r'\b(min|max|step|default|value)=(-?\d+)', match[3]))
            found[match[1]] = {'type': match[2], **attrs,
                               'inactive': 'inactive' in match[3].split('flags=')[-1]
                               if 'flags=' in match[3] else False}
    return found


def selected(root, device):
    current, _, legacy = paths(root)
    if current.is_symlink() or legacy.is_symlink():
        raise ValueError('unsafe camera settings')
    if current.exists():
        row = json.loads(current.read_text())
        if row.get('device') != device:
            raise ValueError('camera settings device mismatch')
        return row
    # Legacy calibration is retained as the rollback position, not an auto-start override.
    fallback = 70
    if legacy.exists():
        old = json.loads(legacy.read_text())
        if old.get('device') == device:
            fallback = old.get('controls', {}).get('focus_absolute', 70)
    return {'device': device, 'mode': 'auto', 'manual_position': fallback}


def validate(row, supported):
    auto = supported.get('focus_automatic_continuous')
    manual = supported.get('focus_absolute')
    if not auto:
        raise ValueError('continuous autofocus unsupported by camera')
    if row.get('mode') not in ('auto', 'manual') or type(row.get('manual_position')) is not int:
        raise ValueError('invalid focus configuration')
    if not manual:
        raise ValueError('manual focus unsupported by camera')
    position = row['manual_position']
    minimum, maximum, step = (manual.get(k) for k in ('min', 'max', 'step'))
    if minimum is None or maximum is None or not step or not minimum <= position <= maximum or (position-minimum) % step:
        raise ValueError('manual focus position outside supported range or step')
    if row['mode'] == 'manual' and manual['inactive'] and not auto:
        raise ValueError('manual focus control inactive')


def apply(device, row, supported):
    validate(row, supported)
    mode = 1 if row['mode'] == 'auto' else 0
    subprocess.run(['v4l2-ctl', '--device=' + device,
                    '--set-ctrl=focus_automatic_continuous=' + str(mode)], check=True, timeout=8)
    if not mode:
        subprocess.run(['v4l2-ctl', '--device=' + device,
                        '--set-ctrl=focus_absolute=' + str(row['manual_position'])], check=True, timeout=8)
    result = subprocess.run(['v4l2-ctl', '--device=' + device,
                             '--get-ctrl=focus_automatic_continuous,focus_absolute'],
                            capture_output=True, text=True, check=True, timeout=8)
    if not re.search(r'focus_automatic_continuous:\s*' + str(mode) + r'\b', result.stdout):
        raise ValueError('autofocus readback mismatch')
    if not mode and not re.search(r'focus_absolute:\s*' + str(row['manual_position']) + r'\b', result.stdout):
        raise ValueError('manual focus readback mismatch')
    return result.stdout


def persist(path, row):
    from .benchmark import durable_json
    if path.is_symlink():
        raise ValueError('unsafe camera settings')
    durable_json(path, row)
