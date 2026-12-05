"""Parse MakeMKV robot output without conflating source and stream IDs.

MakeMKV emits CSV records with quoted commas; retain unknown attributes verbatim.
Input is a completed `makemkvcon -r info disc:<n>` transcript, never a device call.
"""
import csv
import re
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
    disc, titles, messages = {}, {}, []
    counts, malformed = [], False
    for line in text.splitlines() if isinstance(text, str) else text:
        line = line.rstrip('\r\n')
        prefix, sep, payload = line.partition(':')
        if prefix == 'TCOUNT':
            try:
                count = int(payload)
                if count < 0:
                    raise ValueError('negative count')
                counts.append(count)
            except ValueError:
                malformed = True
        if not sep or prefix not in ('CINFO', 'TINFO', 'SINFO'):
            messages.append(line)
            continue
        try:
            row = next(csv.reader([payload], strict=True))
            if prefix == 'CINFO':
                attr, _flags, value = row[:3]
                disc[int(attr)] = value
            elif prefix == 'TINFO':
                source, attr, _flags, value = row[:4]
                title = titles.setdefault(int(source), Title(int(source)))
                title.attributes[int(attr)] = value
            else:
                source, stream, attr, _flags, value = row[:5]
                title = titles.setdefault(int(source), Title(int(source)))
                title.streams.setdefault(int(stream), {})[int(attr)] = value
        except (ValueError, IndexError, csv.Error):
            messages.append(line)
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
    for line in messages:
        match = re.search(r'File (\d{5}\.mpls) \(angle (\d+)\) was added as title #(\d+)', line)
        if match:
            playlist, angle, source = match.groups()
            title = titles.get(int(source))
            if (title and int(angle) >= 1 and (not title.playlist or title.playlist == playlist) and
                    (title.angle is None or title.angle == int(angle))):
                title.playlist, title.angle = playlist, int(angle)
            else:
                for title in titles.values():
                    title.presentation_ambiguous = True
        elif re.search(r'\.mpls\b', line, re.IGNORECASE):
            # Unknown/localized/changed playlist messages cannot silently erase
            # an alternate presentation. Preserve the raw message and detain.
            for title in titles.values():
                title.presentation_ambiguous = True
    if require_complete:
        reason = None
        if malformed:
            reason = 'malformed inventory record'
        elif len(counts) != 1:
            reason = 'missing or repeated TCOUNT'
        elif len(titles) != counts[0] or any(sid < 0 or sid >= counts[0] for sid in titles):
            reason = f'TCOUNT declares {counts[0]} titles but parsed {len(titles)} title IDs'
        elif any(t.duration <= 0 for t in titles.values()):
            reason = 'title duration missing or invalid'
        else:
            for line in messages:
                announced = re.search(r'was added as title #(\d+)', line)
                angle = re.search(
                    r'File (\d{5}\.mpls) \(angle (\d+)\) was added as title #(\d+)', line)
                if announced and int(announced[1]) not in titles:
                    reason = f'announced title #{announced[1]} missing from inventory'
                    break
                if angle:
                    title = titles.get(int(angle[3]))
                    if not title or (title.playlist, title.angle) != (angle[1], int(angle[2])):
                        reason = f'announced angle for title #{angle[3]} not accounted for'
                        break
        if reason:
            raise IncompleteScanError('incomplete MakeMKV scan: ' + reason + '; no title selection')
    return disc, sorted(titles.values(), key=lambda t: t.source_id), messages
