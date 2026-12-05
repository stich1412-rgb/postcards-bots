"""Keep ownership of canceled image debits until compensation is durable."""
import asyncio
import json
from pathlib import Path

from .image_jobs import atomic_write


async def settle(task):
    while True:
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.done():
                return task.result()


def refund_path(db, generation_id):
    return Path(db.path).parent / 'admission-refunds' / (generation_id + '.json')


async def refund_canceled(db, generation_id):
    path = refund_path(db, generation_id)
    # Journal before database I/O; recoverable if the database is unavailable.
    atomic_write(path, json.dumps({'generation_id': generation_id}).encode())
    await db.complete_generation(generation_id, False, 'Image admission interrupted')
    path.unlink(missing_ok=True)


async def replay_refunds(db):
    directory = Path(db.path).parent / 'admission-refunds'
    for path in directory.glob('*.json'):
        generation_id = json.loads(path.read_text())['generation_id']
        if path != refund_path(db, generation_id):
            raise ValueError('Admission refund identity mismatch')
        await db.complete_generation(generation_id, False, 'Image admission interrupted')
        path.unlink(missing_ok=True)
