"""Wait for a committed queue change or the nearest durable retry."""
import asyncio
import time


async def wait_for_queue_change(event: asyncio.Event, due_at: int | None, *, fallback: float) -> None:
    delay = fallback if due_at is None else min(fallback, max(.1, due_at - time.time()))
    try:
        await asyncio.wait_for(event.wait(), timeout=delay)
    except TimeoutError:
        pass
