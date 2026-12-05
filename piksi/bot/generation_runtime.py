"""Increase live photo workers without cancelling jobs or rebuilding the queue."""
from __future__ import annotations

import asyncio


def increase_generation_concurrency(service, target: int) -> dict[str, int]:
    """Run on the service event loop. Repeated calls with the same target are safe."""
    if type(target) is not int or not 1 <= target <= 64:
        raise ValueError("Worker target must be an integer between 1 and 64")
    loop = asyncio.get_running_loop()
    workers = service._generation_workers
    if not service._accepting_generations or not workers:
        raise RuntimeError("Generation workers are not running")
    if any(worker.done() or worker.get_loop() is not loop for worker in workers):
        raise RuntimeError("Existing workers must be alive on the current loop")
    previous = len(workers)
    if target < previous:
        raise ValueError("Live worker reduction is not supported")
    # No await: new tasks cannot consume jobs until all workers are registered.
    added = []
    try:
        for number in range(previous + 1, target + 1):
            added.append(loop.create_task(
                service._generation_worker(number), name=f"generation-worker-{number}"
            ))
    except BaseException:
        for task in added:
            task.cancel()
        raise
    workers.extend(added)
    service._generation_concurrency = target
    return {"previous_workers": previous, "workers": len(workers),
            "active": service._active_generations,
            "queued": service._generation_queue.qsize()}
