"""Resolve one previously identified optical mechanism without trusting srN/sgN numbering."""
import re
import subprocess
from pathlib import Path


class DriveIdentityError(ValueError):
    pass


def resolve(serial, *, sysroot=Path('/sys/class/block'),
            devroot=Path('/dev'), runner=subprocess.run):
    """Return direct block/generic nodes only after a stable identity match.

    A symlink or a matching model alone never authorizes a drive. qualify_drive
    independently verifies the paired nodes, host namespace and ownership.
    """
    if not isinstance(serial, str) or not re.fullmatch(r'[A-Z0-9]{8,32}', serial):
        raise DriveIdentityError('configured optical drive serial is missing or invalid')
    drives = [p for p in sysroot.glob('sr*') if re.fullmatch(r'sr[0-9]+', p.name)]
    if not drives:
        return None
    if len(drives) != 1:
        raise DriveIdentityError('more than one optical drive; ownership cannot be assigned')
    drive = drives[0]
    try:
        vendor = (drive / 'device' / 'vendor').read_text().strip()
        model = (drive / 'device' / 'model').read_text().strip()
        generic = (drive / 'device' / 'generic').resolve(strict=True)
        node = devroot / drive.name
        generic_node = devroot / generic.name
        if (vendor != 'ASUS' or model != 'BW-16D1HT' or
                not re.fullmatch(r'sg[0-9]+', generic.name) or
                generic_node.parent != devroot or not node.exists() or
                not generic_node.exists()):
            raise DriveIdentityError('optical drive model or paired SCSI node differs from approved hardware')
        # Symlink names are not an identity authority: confirm the serial from
        # the currently attached device's udev properties, then use direct nodes.
        info = runner(['udevadm', 'info', '--query=property', '--name=' + str(node)],
                      capture_output=True, text=True, timeout=10, check=False)
        properties = dict(line.split('=', 1) for line in info.stdout.splitlines()
                          if '=' in line) if info.returncode == 0 else {}
        if properties.get('ID_SERIAL_SHORT') != serial:
            raise DriveIdentityError('optical drive serial not confirmed; refusing unmatched mechanism')
        return str(node), str(generic_node)
    except (OSError, subprocess.TimeoutExpired, RuntimeError) as exc:
        raise DriveIdentityError('optical drive identity unavailable') from exc
