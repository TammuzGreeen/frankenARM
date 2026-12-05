"""Import MakeMKV's hashed-key archive (_private_data.tar) into UARM's private home.

makemkvcon 2.0.0 on Linux does not download hashed-key (HK) data by itself, while
the desktop GUI does. The GUI's archive lives in its data folder (Windows default:
the Videos folder). UARM installs a copy into its own MakeMKV data folder; the
archive is MakeMKV-managed and private, so it is validated, never extracted and
never printed.
"""
import datetime
import os
import re
import shutil
import tarfile
from pathlib import Path

ARCHIVE = '_private_data.tar'
MAX_BYTES = 512 * 1024 ** 2
MEMBER = re.compile(r'[A-Za-z0-9_.\-]{1,128}')  # flat names; MakeMKV uses --index-<sha1>.bin


class KeyImportError(ValueError):
    pass


def inspect_archive(source):
    """Return (members, hashed-key members) of a plausible MakeMKV private archive."""
    source = Path(source)
    if source.is_symlink() or not source.is_file():
        raise KeyImportError('archive must be a regular file')
    if source.stat().st_size > MAX_BYTES:
        raise KeyImportError('archive is unexpectedly large')
    try:
        with tarfile.open(source, mode='r:') as archive:
            members = archive.getmembers()
    except (tarfile.TarError, OSError) as exc:
        raise KeyImportError('not an uncompressed tar archive') from exc
    for member in members:
        if (not member.isfile() or not MEMBER.fullmatch(member.name) or
                member.name in ('.', '..')):
            raise KeyImportError('archive contains an unexpected entry')
    hashed = [m for m in members if re.fullmatch(r'hkd_[0-9a-f]{8}\.bin', m.name)]
    if not hashed:
        raise KeyImportError('archive holds no hashed-key data (hkd_*.bin); '
                             'use the copy from the desktop MakeMKV data folder')
    return len(members), len(hashed)


def import_archive(source, home, *, busy=None, now=None, keep=3):
    """Validate a private copy, back up the current archive, then install it (0600)."""
    source = Path(source)
    if source.is_symlink() or not source.is_file():
        raise KeyImportError('archive must be a regular file')
    if source.stat().st_size > MAX_BYTES:
        raise KeyImportError('archive is unexpectedly large')
    if busy is None:
        from .hardware import optical_processes as busy
    busy()  # Never replace key data while MakeMKV may be reading it.
    home = Path(home)
    prefs = home / '.MakeMKV'
    data = prefs / 'data'
    for path in (home, prefs, data):
        if path.is_symlink():
            raise KeyImportError('unsafe MakeMKV home')
    data.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = data / ARCHIVE
    if target.is_symlink():
        raise KeyImportError('unsafe existing archive')
    # Copy first and validate the copy, so what is checked is what is installed.
    temporary = data / f'.{ARCHIVE}.import-{os.getpid()}'
    backup = None
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, 'wb') as output, open(source, 'rb') as stream:
            shutil.copyfileobj(stream, output)
            output.flush()
            os.fsync(output.fileno())
        members, hashed = inspect_archive(temporary)
        if target.exists():
            stamp = (now or datetime.datetime.now(datetime.timezone.utc)).strftime('%Y%m%dT%H%M%SZ')
            backup = data / f'{ARCHIVE}.bak-{stamp}'
            if backup.exists() or backup.is_symlink():
                raise KeyImportError('backup name already taken; retry')
            shutil.copy2(target, backup)
            backup.chmod(0o600)
        os.replace(temporary, target)
    finally:
        if temporary.exists():
            temporary.unlink()
    # Each backup is a full archive; keep only the newest few.
    backups = sorted(p for p in data.glob(f'{ARCHIVE}.bak-*')
                     if p.is_file() and not p.is_symlink())
    for old in backups[:-keep] if keep else backups:
        old.unlink()
    return {'target': str(target), 'backup': str(backup) if backup else None,
            'members': members, 'hashed_keys': hashed}
