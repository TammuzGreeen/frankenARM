"""Guarded FLAC Vorbis comments, adapted from recognition_helper.audio_tags.

Only a verified, source-owned detained FLAC may reach this function. It never
reads a drive or calls ARM. The original is unchanged until staged verification.
"""
import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path


def audio_frames_hash(path):
    with Path(path).open('rb') as stream:
        if stream.read(4) != b'fLaC':
            raise ValueError('not a native FLAC')
        while True:
            header = stream.read(4)
            if len(header) != 4:
                raise ValueError('truncated FLAC metadata')
            stream.seek(int.from_bytes(header[1:], 'big'), 1)
            if header[0] & 128:
                break
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
        return digest.hexdigest()


def planned_tags(category, facts):
    """Never infer an audiobook author from its performer or narrator."""
    track = facts['track']
    if type(track) is not int or track < 1:
        raise ValueError('physical track number required')
    album = facts['book' if category == 'audiobook' else 'album']
    if not isinstance(album, str) or not album.strip():
        raise ValueError('identified album/work required')
    tags = {'ALBUM': album, 'TRACKNUMBER': str(track)}
    if type(facts.get('track_total')) is int and facts['track_total'] >= track:
        tags['TRACKTOTAL'] = str(facts['track_total'])
    for field, label in (('track_title', 'TITLE'), ('disc', 'DISCNUMBER'),
                         ('disc_total', 'DISCTOTAL'), ('year', 'DATE'),
                         ('author', 'AUTHOR'), ('narrator', 'NARRATOR'),
                         ('performer', 'PERFORMER')):
        if facts.get(field) not in (None, ''):
            tags[label] = str(facts[field])
    if category == 'audiobook':
        if facts.get('author'):
            tags['ARTIST'] = tags['ALBUMARTIST'] = str(facts['author'])
        if facts.get('performer') or facts.get('artist'):
            tags['PERFORMER'] = str(facts.get('performer') or facts['artist'])
    else:
        artist = facts.get('artist')
        if not isinstance(artist, str) or not artist.strip():
            raise ValueError('identified artist required')
        tags['ARTIST'] = tags['ALBUMARTIST'] = artist
    return tags


def tag_completed_flac(path, category, facts):
    """Copy-stage/comment/roundtrip/test; replacement never changes audio frames."""
    if category not in ('music', 'audiobook'):
        raise ValueError('not audio')
    path = Path(path)
    tags = planned_tags(category, facts)
    before = audio_frames_hash(path)
    fd, name = tempfile.mkstemp(prefix='DETAINED_tag_', suffix='.flac', dir=path.parent)
    os.close(fd)
    stage = Path(name)
    try:
        shutil.copyfile(path, stage)
        if category == 'audiobook':
            for key in ('ARTIST', 'ALBUMARTIST', 'AUTHOR', 'NARRATOR', 'PERFORMER'):
                if key not in tags:
                    result = subprocess.run(['metaflac', '--remove-tag=' + key, str(stage)],
                        capture_output=True, timeout=120, check=False)
                    if result.returncode:
                        raise ValueError('FLAC disputed role removal failed; original retained')
        for key, value in tags.items():
            result = subprocess.run(['metaflac', '--remove-tag=' + key,
                '--set-tag=' + key + '=' + value, str(stage)],
                capture_output=True, timeout=120, check=False)
            if result.returncode:
                raise ValueError('FLAC tag writer failed; original retained')
        for key, value in tags.items():
            result = subprocess.run(['metaflac', '--show-tag=' + key, str(stage)],
                capture_output=True, timeout=120, check=True)
            if result.stdout.decode('utf-8', errors='replace').strip() != key + '=' + value:
                raise ValueError('FLAC tag verification failed; original retained')
        if audio_frames_hash(stage) != before:
            raise ValueError('FLAC audio frames changed during tagging')
        subprocess.run(['flac', '--test', '--silent', str(stage)],
                       check=True, capture_output=True, timeout=120)
        with stage.open('rb') as handle:
            os.fsync(handle.fileno())
        os.replace(stage, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        return {'audio_frames_sha256': before, 'audio_frames_unchanged': True,
                'flac_integrity_ok': True, 'tags': tags}
    finally:
        stage.unlink(missing_ok=True)
