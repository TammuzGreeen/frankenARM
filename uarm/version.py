"""Which commit a running service was started from.

Each long-running service calls software() at startup, so a later checkout in
the same directory does not change what the running process reports.
"""
import functools
import os
import subprocess
from pathlib import Path


@functools.lru_cache(maxsize=None)
def software():
    """Return {'commit', 'tag', 'dirty'}; unknown values are None, never guessed."""
    # Images have no Git metadata: the build records it in the environment.
    built = os.environ.get('UARM_BUILD_COMMIT')
    if built:
        return {'commit': built, 'tag': os.environ.get('UARM_BUILD_TAG') or None, 'dirty': False}
    root = Path(__file__).resolve().parent.parent

    def git(*args):
        try:
            result = subprocess.run(['git', '-C', str(root), *args], capture_output=True,
                                    text=True, timeout=10, check=False)
        except (OSError, subprocess.SubprocessError):
            return None
        return result.stdout.strip() if result.returncode == 0 else None

    commit = git('rev-parse', 'HEAD')
    if not commit:
        return {'commit': None, 'tag': None, 'dirty': None}
    changes = git('status', '--porcelain')
    return {'commit': commit, 'tag': git('describe', '--tags', '--exact-match', 'HEAD'),
            'dirty': None if changes is None else bool(changes)}


def consistent(*services):
    """True only if every service reports one identical, clean commit."""
    return (all(isinstance(row, dict) and row.get('commit') and row.get('dirty') is False
                for row in services) and len({row['commit'] for row in services}) == 1)
