"""Parse MakeMKV robot output without conflating source and stream IDs.

MakeMKV emits CSV records with quoted commas; retain unknown attributes verbatim.
Input is a completed `makemkvcon -r info disc:<n>` transcript, never a device call.
"""
import csv
import re
from collections import deque
from dataclasses import dataclass, field


class IncompleteScanError(ValueError):
    """A raw capture cannot safely supply a title-selection inventory."""


@dataclass
class Title:
    source_id: int
    duration: int = 0
    chapters: int | None = None
    playlist: str | None = None
    segments: tuple[int, ...] = ()
    attributes: dict[int, str] = field(default_factory=dict)
    streams: dict[int, dict[int, str]] = field(default_factory=dict)
    angle: int | None = None
    presentation_ambiguous: bool = False


def duration_seconds(value):
    try:
        hours, minutes, seconds = map(int, value.split(':'))
        if not 0 <= minutes < 60 or not 0 <= seconds < 60 or hours < 0:
            raise ValueError(value)
        return hours * 3600 + minutes * 60 + seconds
    except (ValueError, AttributeError):
        return 0


def scan_problems(messages, *, limit=8):
    """Readable MakeMKV warnings that explain missing titles; nothing is inferred."""
    refused, skipped, unreadable = [], [], []
    # MakeMKV probes a protected disc before switching to direct access (1011,
    # 3007); that refused read is expected when the switch follows.
    direct = max((index for index, line in enumerate(messages)
                  if line.startswith(('MSG:1011,', 'MSG:3007,'))), default=-1)
    for index, line in enumerate(messages):
        if index < direct and 'SCRAMBLED SECTOR WITHOUT AUTHENTICATION' in line:
            continue
        # 3303 unknown disc key, 5010 open failed, 5021/5055 program or key expired.
        if not line.startswith(('MSG:3015,', 'MSG:2003,', 'MSG:3303,', 'MSG:5010,',
                                'MSG:5021,', 'MSG:5055,')):
            continue
        try:
            row = next(csv.reader([line[4:]], strict=True))
            if row[0] == '3015':
                skipped.append(row[3][:200])
            elif row[0] != '2003':
                refused.append(row[3][:200])
            else:  # parameters: error, drive description (omitted), byte offset
                unreadable.append(f'Read error at byte {int(row[7])}: {row[5][:160]}')
        except (ValueError, IndexError, csv.Error):
            continue
    return list(dict.fromkeys(refused + skipped + unreadable))[:limit]


def unknown_disc_key(messages):
    """MakeMKV read the disc but has no AACS volume key (MSG:3303)."""
    return any(line.startswith('MSG:3303,') for line in messages)


def extraction_messages(lines, *, limit=6):
    """MakeMKV's own failure statements from an extraction, then read errors."""
    failures = []
    for line in lines:
        if not line.startswith('MSG:') or line.startswith('MSG:2003,'):
            continue
        try:
            text = next(csv.reader([line[4:]], strict=True))[3]
        except (ValueError, IndexError, csv.Error):
            continue
        if 'fail' in text.casefold() or 'error' in text.casefold():
            failures.append(text[:200])
    return list(dict.fromkeys(list(dict.fromkeys(failures))[-limit:] +
                              scan_problems(lines, limit=limit)))


def parse_info(text, *, require_complete=False):
    """Parse text or streamed records; physical scans require counted inventory."""
    disc, titles = {}, {}
    messages = deque(maxlen=2000) if require_complete else []
    count, count_records, malformed = None, 0, False
    title_records, announced, angles = set(), set(), {}
    ambiguous, bad_angles = False, False

    def message(line):
        nonlocal ambiguous, bad_angles, malformed
        messages.append(line[:8192] if require_complete else line)
        # Semantic accounting must not depend on the bounded diagnostic window.
        declaration = re.search(r'was added as title #(\d+)', line)
        if declaration:
            sid = int(declaration[1])
            if 0 <= sid < 100000:
                announced.add(sid)
            else:
                malformed = True
        match = re.search(r'File (\d{5}\.mpls) \(angle (\d+)\) was added as title #(\d+)', line)
        if match:
            playlist, angle, sid = match.groups()
            sid, angle = int(sid), int(angle)
            if not 0 <= sid < 100000:
                bad_angles = True
                return
            if sid in angles and angles[sid] != (playlist, angle):
                bad_angles = True
            angles[sid] = (playlist, angle)
        elif re.search(r'\.mpls\b', line, re.IGNORECASE):
            ambiguous = True

    lines = text.splitlines(keepends=True) if isinstance(text, str) else text
    for line in lines:
        if require_complete and not line.endswith('\n'):
            malformed = True
        line = line.rstrip('\r\n')
        prefix, sep, payload = line.partition(':')
        if prefix == 'TCOUNT':
            count_records += 1
            try:
                if not sep or not payload.isdecimal():
                    raise ValueError('invalid count')
                count = int(payload)
                if not 0 <= count <= 100000:
                    raise ValueError('count outside supported title range')
            except ValueError:
                malformed = True
        if not sep or prefix not in ('CINFO', 'TINFO', 'SINFO'):
            if require_complete and prefix in ('CINFO', 'TINFO', 'SINFO'):
                malformed = True
            message(line)
            continue
        try:
            row = next(csv.reader([payload], strict=True))
            if require_complete:
                length = {'CINFO': 3, 'TINFO': 4, 'SINFO': 5}[prefix]
                if len(row) != length or any(not v.isdecimal() for v in row[:-1]):
                    raise ValueError('malformed robot attribute')
                if prefix in ('TINFO', 'SINFO') and not 0 <= int(row[0]) < 100000:
                    raise ValueError('title ID outside supported range')
            if prefix == 'CINFO':
                attr, _flags, value = row[:3]
                disc[int(attr)] = value
            elif prefix == 'TINFO':
                source, attr, _flags, value = row[:4]
                title = titles.setdefault(int(source), Title(int(source)))
                title.attributes[int(attr)] = value
                title_records.add(int(source))
                if require_complete and int(attr) == 9 and not re.fullmatch(r'\d+:[0-5]\d:[0-5]\d', value):
                    raise ValueError('malformed title duration')
            else:
                source, stream, attr, _flags, value = row[:5]
                title = titles.setdefault(int(source), Title(int(source)))
                title.streams.setdefault(int(stream), {})[int(attr)] = value
        except (ValueError, IndexError, csv.Error):
            message(line)
            malformed = True
    for title in titles.values():
        title.duration = duration_seconds(title.attributes.get(9, ''))
        try:
            title.chapters = int(title.attributes[8])
        except (KeyError, ValueError):
            pass
        title.playlist = title.attributes.get(16)
        raw = title.attributes.get(26, '')
        if raw and all(part.isdecimal() for part in raw.split(',')):
            title.segments = tuple(map(int, raw.split(',')))
    # Keep the explicit title-to-angle relation, never infer original/enhanced
    # from angle ordering. Unrecognized/localized messages remain retained.
    for sid, (playlist, angle) in angles.items():
        title = titles.get(sid)
        if title and angle >= 1 and (not title.playlist or title.playlist == playlist):
            title.playlist, title.angle = playlist, angle
        else:
            bad_angles = True
    if ambiguous or bad_angles:
        for title in titles.values():
            title.presentation_ambiguous = True
    if require_complete:
        reason = None
        if malformed:
            reason = 'malformed inventory record'
        elif count_records != 1 or count is None:
            reason = 'missing or repeated TCOUNT'
        elif len(titles) != count or any(sid < 0 or sid >= count for sid in titles):
            reason = f'TCOUNT declares {count} titles but parsed {len(titles)} title IDs'
        elif title_records != set(titles) or any(t.duration <= 0 for t in titles.values()):
            reason = 'title duration missing or invalid'
        elif announced - set(titles):
            reason = f'announced title #{min(announced - set(titles))} missing from inventory'
        elif bad_angles:
            reason = 'announced angle mapping not accounted for'
        if reason:
            raise IncompleteScanError('incomplete MakeMKV scan: ' + reason + '; no title selection')
    return disc, sorted(titles.values(), key=lambda t: t.source_id), list(messages)
