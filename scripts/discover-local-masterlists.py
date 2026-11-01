"""Import whitelisted, public local ARM reference documents into ignored state."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from uarm.masterlist_discovery import discover

if __name__ == '__main__':
    project = Path(__file__).resolve().parents[2] / 'ARM-ripper-vision'
    state = Path(__file__).resolve().parents[1] / 'state' / 'benchmark'
    result = discover(project, state / 'masterlists', report_path=state / 'masterlist-discovery.json')
    print(json.dumps({k: v for k, v in result.items() if k != 'sources'}, indent=2))
