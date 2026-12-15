"""Run only a synthetic in-repository demonstration."""
import argparse
import asyncio
from pathlib import Path

from .scan import Title
from .store import Store
from .workflow import run_simulated


async def _demo(path):
    store = Store(path / 'uarm.db')
    async def identify(_cycle):
        await asyncio.sleep(.05)
        return {0: {'title': 'Synthetic Movie', 'source_id': 0}}
    cycle, plan, released = await run_simulated(store, path, [Title(0, duration=7200)], 'movie', identify)
    print('SIMULATION ONLY:', cycle, 'sources:', plan.selected, 'released:', [str(p) for p in released])
    store.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--state', type=Path, default=Path('state'))
    args = parser.parse_args()
    asyncio.run(_demo(args.state))
