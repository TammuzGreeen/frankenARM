"""Bounded subtitle evidence; never imply image subtitles were OCR'd."""
import hashlib
import json
from pathlib import Path

from .extract import run_process


TEXT_CODECS = frozenset(('subrip', 'ass', 'ssa', 'webvtt', 'mov_text', 'text'))
IMAGE_CODECS = frozenset(('hdmv_pgs_subtitle', 'dvd_subtitle', 'dvb_subtitle', 'xsub'))


async def analyze_subtitles(store, cycle, root, *, ffmpeg='ffmpeg', max_bytes=1024 * 1024):
    """Convert recognized text streams to run-scoped SRT; retain metadata for all."""
    root = Path(root).resolve()
    scope = json.loads(store.cycle(cycle)['evidence'])
    detention = Path(scope.get('detention_root', root / 'detention'))
    records = []
    for source in store.sources(cycle):
        if source['state'] != 'complete':
            continue
        media = Path(source['path'])
        evidence = json.loads(source['evidence'])
        if (media.suffix.lower() != '.mkv' or media.is_symlink() or
                detention.is_symlink() or media.parent.resolve() != detention / cycle / f'source-{source["source_id"]}' or
                evidence.get('verified') is not True):
            continue
        for stream in evidence.get('streams', []):
            if stream.get('codec_type') != 'subtitle':
                continue
            index, codec = stream.get('index'), stream.get('codec_name')
            item = {'source_id': source['source_id'], 'index': index, 'codec': codec,
                    'language': (stream.get('tags') or {}).get('language', 'und'),
                    'kind': ('text' if codec in TEXT_CODECS else
                             'image; OCR unavailable' if codec in IMAGE_CODECS else 'unknown'),
                    'engram_external_subtitle_import': 'unsupported; embedded MKV copied only'}
            if item['kind'] == 'text' and type(index) is int and index >= 0:
                folder = root / 'subtitles' / cycle / f'source-{source["source_id"]}'
                folder.mkdir(parents=True, exist_ok=True)
                target = folder / f'DETAINED_{cycle}_source{source["source_id"]}_stream{index}.srt'
                try:
                    await run_process([ffmpeg, '-hide_banner', '-loglevel', 'error',
                        '-nostdin', '-i', str(media), '-map', f'0:{index}',
                        '-c:s', 'srt', str(target)], cwd=folder, timeout=120, stall=120)
                    if target.is_symlink() or not target.is_file() or not 0 < target.stat().st_size <= max_bytes:
                        raise ValueError('subtitle conversion absent or oversized')
                    item.update(path=str(target), bytes=target.stat().st_size,
                                sha256=hashlib.sha256(target.read_bytes()).hexdigest(), status='extracted')
                except (OSError, ValueError, RuntimeError) as exc:
                    item.update(status='unavailable', error=type(exc).__name__)
            records.append(item)
    return records
