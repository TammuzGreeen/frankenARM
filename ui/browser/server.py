"""Serve built assets through the real Python handler, without production state."""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from uarm.config import load
from uarm.web import App

state = ROOT / 'state' / 'benchmark-v4' / 'ui-browser'
state.mkdir(parents=True, exist_ok=True)
with tempfile.TemporaryDirectory(dir=state) as directory:
    config = load(environ={
        'UARM_ENV_FILE': str(state / 'no-env-file'),
        'UARM_STATE': directory,
        'UARM_HARDWARE_ENABLED': '0',
        'UARM_MODE': 'simulation',
    })
    with App(('127.0.0.1', 18747), directory, config=config) as server:
        server.serve_forever()
