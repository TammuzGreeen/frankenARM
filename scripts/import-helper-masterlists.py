#!/usr/bin/env python3
"""Repeatable import of pinned Recognition Helper references into ignored state."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from uarm.masterlists import import_helper


def main():
    project = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser()
    parser.add_argument('--helper', type=Path, default=project.parent / 'recognition-helper')
    parser.add_argument('--destination', type=Path, default=project / 'state/benchmark/masterlists')
    args = parser.parse_args()
    target = args.destination.resolve()
    if not target.is_relative_to((project / 'state').resolve()):
        parser.error('imports must stay under UARM ignored state')
    print(json.dumps(import_helper(args.helper, target), indent=2))


if __name__ == '__main__':
    main()
