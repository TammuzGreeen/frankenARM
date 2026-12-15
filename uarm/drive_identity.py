"""Resolve one previously identified optical mechanism without trusting srN/sgN numbering."""
import contextlib
import re
import subprocess
import uuid
from pathlib import Path

from .hardware import DriveLease, QualificationError, qualify_drive

# Reported by the approved drive's JMicron USB bridge; identifies no mechanism.
BRIDGE_PLACEHOLDER = '0123456789ABCDEF'
_QUOTED = r'"((?:[^"\\]|\\.)*)"'
_DRV = re.compile(r'DRV:\d+,\d+,\d+,\d+,' + ','.join([_QUOTED] * 3))
# Positive confirmations only, for the current USB attachment of this process.
_confirmed = {}


# sysfs (vendor, model) of the approved mechanism; the firmware serial still decides.
APPROVED_MODEL = ('HL-DT-ST', 'BD-RE BU40N')


class DriveIdentityError(ValueError):
    pass


def probe_command(install, image, drive, generic, name):
    """List drives (disc:9999 opens no title) in the device-limited MakeMKV container."""
    return ['sudo', '-n', 'docker', 'run', '--rm', '--name', name, '--network', 'none',
            '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
            '--group-add', str(Path(drive).stat().st_gid),
            '--device', str(drive), '--device', str(generic),
            '--tmpfs', '/tmp:size=64m,nosuid,nodev',
            '--mount', f'type=bind,src={install},dst=/uarm-tools,readonly',
            '-e', 'HOME=/tmp', '-e', 'LD_LIBRARY_PATH=/uarm-tools/lib',
            '--entrypoint', '/uarm-tools/bin/makemkvcon', image,
            '-r', 'info', 'disc:9999']


def _attachment(device):
    """Sysfs path and USB bus/device numbers; they change when the drive is replugged."""
    path = device.resolve(strict=True)
    for parent in (path, *path.parents):
        if (parent / 'busnum').is_file() and (parent / 'devnum').is_file():
            return (str(path), (parent / 'busnum').read_text().strip(),
                    (parent / 'devnum').read_text().strip())
    raise DriveIdentityError('optical drive USB attachment cannot be identified')


def _list_drives(command, name, runner, timeout):
    result = None
    try:
        result = runner(command, capture_output=True, text=True, errors='replace',
                        timeout=timeout, check=False)
    finally:
        if result is None or result.returncode != 0:
            # Killing the docker client does not stop its container.
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                runner(['sudo', '-n', 'docker', 'rm', '-f', name],
                       capture_output=True, timeout=20, check=False)
    if result.returncode != 0:
        raise DriveIdentityError('optical drive serial probe failed')
    return result.stdout


def _firmware_serial(output, node):
    """Last word of the drive name in the single MakeMKV DRV entry for this node."""
    names = [match[1] for match in map(_DRV.fullmatch, output.splitlines())
             if match and match[3] == node]
    words = names[0].split() if len(names) == 1 else []
    if not words:
        raise DriveIdentityError('optical drive serial not reported for this drive node')
    return words[-1]


def resolve(serial, *, install=None, image=None, state=None, sysroot=Path('/sys/class/block'),
            devroot=Path('/dev'), runner=subprocess.run, qualify=qualify_drive,
            cache=_confirmed, timeout=90):
    """Return direct block/generic nodes only after a stable identity match.

    A symlink or a matching model alone never authorizes a drive. The serial is
    the drive firmware's, as listed by MakeMKV; the udev serial belongs to the
    USB bridge and is never consulted. A confirmation is reused only while the
    nodes and USB attachment are unchanged. Probing requires an owner-free drive.
    """
    if (not isinstance(serial, str) or not re.fullmatch(r'[A-Z0-9]{8,32}', serial) or
            serial == BRIDGE_PLACEHOLDER):
        raise DriveIdentityError('configured optical drive serial is missing or invalid')
    drives = [p for p in sysroot.glob('sr*') if re.fullmatch(r'sr[0-9]+', p.name)]
    if len(drives) != 1:
        cache.clear()
        if not drives:
            return None
        raise DriveIdentityError('more than one optical drive; ownership cannot be assigned')
    drive = drives[0]
    try:
        vendor = (drive / 'device' / 'vendor').read_text().strip()
        model = (drive / 'device' / 'model').read_text().strip()
        generic = (drive / 'device' / 'generic').resolve(strict=True)
        node = devroot / drive.name
        generic_node = devroot / generic.name
        if ((vendor, model) != APPROVED_MODEL or
                not re.fullmatch(r'sg[0-9]+', generic.name) or
                generic_node.parent != devroot or not node.exists() or
                not generic_node.exists()):
            raise DriveIdentityError('optical drive model or paired SCSI node differs from approved hardware')
        pair = str(node), str(generic_node)
        attachment = _attachment(drive / 'device')
        key = (serial, *pair, *attachment)
        if cache.get('key') == key:
            return pair
        cache.clear()
        if not install or not image:
            raise DriveIdentityError(
                'optical drive serial check requires the bookworm-container MakeMKV runtime')
        with DriveLease(state) if state else contextlib.nullcontext():
            qualify(*pair, root=sysroot, dev_root=devroot)
            name = 'uarm-drive-probe-' + uuid.uuid4().hex
            output = _list_drives(probe_command(install, image, *pair, name),
                                  name, runner, timeout)
        if _firmware_serial(output, pair[0]) != serial:
            raise DriveIdentityError('optical drive serial not confirmed; refusing unmatched mechanism')
        if _attachment(drive / 'device') != attachment:
            raise DriveIdentityError('optical drive reattached during serial check')
        cache['key'] = key
        return pair
    except QualificationError as exc:
        raise DriveIdentityError('optical drive unavailable for serial check: ' + str(exc)) from exc
    except (OSError, subprocess.TimeoutExpired, RuntimeError) as exc:
        raise DriveIdentityError('optical drive identity unavailable') from exc
