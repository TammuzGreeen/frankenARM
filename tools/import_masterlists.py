"""Import reviewed masterlist files into the live catalogue, backing it up first.

Usage: python3 tools/import_masterlists.py --state <UARM state> [--dry-run] FILE...

Uses the same reviewed import as POST /api/masterlists/import. A file whose
reference IDs are already present is skipped only when the stored copy is
identical; a differing copy is refused, never overwritten. Imported references
are descriptive and unverified; this grants no publication authority.
"""
import argparse
import hashlib
import json
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from uarm.masterlists import expand, import_document, load  # noqa: E402


def digest_tree(folder):
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(folder.iterdir()) if path.is_file()}


def backup(folder, root, now=None):
    """Copy the whole catalogue and verify every file's digest before any write."""
    stamp = (now or datetime.now(timezone.utc)).strftime('%Y%m%dT%H%M%SZ')
    target = root / f'masterlists-{stamp}'
    if target.exists():
        raise ValueError('backup target already exists')
    root.mkdir(parents=True, exist_ok=True)
    shutil.copytree(folder, target, symlinks=True)
    if digest_tree(target) != digest_tree(folder):
        raise ValueError('backup verification failed')
    return target


def plan(files, folder):
    """Decide per file: import, already present (identical), or refuse."""
    present = {}
    for path in sorted(folder.glob('*.json')) if folder.is_dir() else []:
        try:
            present[path.name] = json.loads(path.read_text())
        except ValueError:
            continue
    known = {ref['id'] for ref in load(folder)}
    rows = []
    for source in files:
        source = Path(source)
        document = json.loads(source.read_text())
        ids = {ref['id'] for ref in expand(document, source.name)}
        name = 'import-' + re.sub(r'[^a-z0-9-]+', '-', source.stem.lower()).strip('-') + '.json'
        if not ids & known:
            rows.append({'source': str(source), 'file': name, 'action': 'import', 'document': document})
        elif present.get(name) == document and ids <= known:
            rows.append({'source': str(source), 'file': name, 'action': 'already_imported'})
        else:
            raise ValueError(f'{source.name}: reference IDs already exist with different content; '
                             'refusing to overwrite')
    return rows


def run(files, state, dry_run=False, now=None):
    folder, backups = Path(state) / 'masterlists', Path(state) / 'backups'
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError('live masterlist folder missing or unsafe')
    before = load(folder)
    rows = plan(files, folder)
    todo = [row for row in rows if row['action'] == 'import']
    report = {'before_references': len(before), 'backup': None,
              'files': [{k: v for k, v in row.items() if k != 'document'} for row in rows]}
    if dry_run or not todo:
        return report
    report['backup'] = str(backup(folder, backups, now))
    for row in todo:
        result = import_document(row['document'], folder, row['file'])
        row['references'] = result['references']
    after = load(folder)
    expected = len(before) + sum(row['references'] for row in todo)
    if len(after) != expected:
        raise ValueError(f'post-import load returned {len(after)} references, expected {expected}')
    report['after_references'] = len(after)
    report['files'] = [{k: v for k, v in row.items() if k != 'document'} for row in rows]
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--state', required=True)
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('files', nargs='+')
    args = parser.parse_args(argv)
    print(json.dumps(run(args.files, args.state, args.dry_run), indent=2))


if __name__ == '__main__':
    main()
