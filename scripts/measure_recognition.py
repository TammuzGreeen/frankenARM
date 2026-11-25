"""Foreground NUC measurement using retained photos only; no drive access."""
import argparse
import asyncio
import json
import platform
import threading
import time
from pathlib import Path

from uarm.config import load
from uarm.recognition import two_engines


def memory():
    values = {}
    for line in Path('/proc/meminfo').read_text().splitlines():
        key, value = line.split(':', 1)
        if key in ('MemTotal', 'MemAvailable', 'SwapTotal', 'SwapFree'):
            values[key] = int(value.split()[0])
    return values


def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument('photos', nargs='+')
    parser.add_argument('--output', required=True)
    parser.add_argument('--endpoint', default='http://127.0.0.1:18738')
    args = parser.parse_args()
    output = Path(args.output).resolve()
    root = Path('state').resolve()
    if not output.is_relative_to(root):
        parser.error('measurement output must be under ignored state/')
    output.parent.mkdir(parents=True, exist_ok=True)
    config = load(path=root / '.no-env-measurement', environ={
        'UARM_STATE': str(root), 'UARM_OLLAMA_URL': args.endpoint,
        'UARM_RECOGNITION_PROFILE': 'current-nuc'})
    before, samples = memory(), []
    stop = threading.Event()

    def sample():
        while not stop.is_set():
            samples.append(memory())
            stop.wait(.5)

    worker = threading.Thread(target=sample)
    worker.start()
    started = time.monotonic()
    try:
        observations = asyncio.run(two_engines(config, args.photos))
    finally:
        stop.set()
        worker.join()
    after = memory()
    report = {'profile': config.recognition_profile, 'host': platform.node(),
              'elapsed_seconds': round(time.monotonic() - started, 2),
              'physical_disc_test': False, 'memory_kib_before': before,
              'memory_kib_after': after,
              'minimum_available_kib': min(s['MemAvailable'] for s in samples),
              'maximum_swap_used_kib': max(s['SwapTotal'] - s['SwapFree'] for s in samples),
              'sample_count': len(samples), 'observations': observations}
    output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({key: value for key, value in report.items() if key != 'observations'}, indent=2))
    print(json.dumps([{'engine': o['engine'], 'error': o.get('error'),
                       'pipeline_seconds': o.get('pipeline_seconds')} for o in observations]))


if __name__ == '__main__':
    main()
