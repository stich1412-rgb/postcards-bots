"""Private cross-process MAX request scheduler; never receives API credentials."""
from __future__ import annotations

import asyncio
import os
import re
from collections import Counter, deque
from contextlib import suppress

from aiohttp import web


class Bucket:
    def __init__(self, rate: float = 28.0, background_rate: float = 5.0):
        if not 0 < background_rate <= rate <= 30:
            raise ValueError("Expected 0 < background rate <= total rate <= 30")
        self.interval = 1 / rate
        self.background_interval = 1 / background_rate
        self.queues = {"interactive": deque(), "background": deque()}
        self.wake = asyncio.Event()
        self.next_at = 0.0
        self.background_next_at = 0.0
        self.cooldown_until = 0.0
        self.dialog_next_at: dict[str, float] = {}
        self._grants = 0
        self.history = deque()
        self.worker = asyncio.create_task(self.run())

    def enqueue(self, priority: str, dialog: str | None = None) -> asyncio.Future:
        if sum(len(q) for q in self.queues.values()) >= 2048:
            raise web.HTTPServiceUnavailable(text="Scheduler queue full")
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        self.queues[priority].append((future, loop.time(), dialog))
        self.wake.set()
        return future

    def cooldown(self, seconds: float, dialog: str | None = None) -> None:
        until = asyncio.get_running_loop().time() + seconds
        if dialog is None:
            self.cooldown_until = max(self.cooldown_until, until)
        else:
            self.dialog_next_at[dialog] = max(self.dialog_next_at.get(dialog, 0.0), until)
        self.wake.set()

    def _ready_item(self, priority: str, now: float) -> tuple[int | None, float | None]:
        """Find an eligible dialog without blocking unrelated recipients."""
        earliest = None
        for index, (future, _, dialog) in enumerate(self.queues[priority]):
            if future.done():
                continue
            due = self.dialog_next_at.get(dialog, 0.0) if dialog else 0.0
            if due <= now:
                return index, earliest
            earliest = due if earliest is None else min(earliest, due)
        return None, earliest

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            self.wake.clear()
            for name, queue in self.queues.items():
                if any(item[0].done() for item in queue):
                    self.queues[name] = deque(item for item in queue if not item[0].done())
            if not any(self.queues.values()):
                await self.wake.wait()
                continue
            now = loop.time()
            global_due = max(self.next_at, self.cooldown_until)
            interactive_index, interactive_due = self._ready_item("interactive", now)
            background_index, background_due = self._ready_item("background", now)
            priority = None
            index = None
            if interactive_index is not None:
                priority, index = "interactive", interactive_index
            elif background_index is not None and self.background_next_at <= now:
                priority, index = "background", background_index
            due = global_due
            if priority is None:
                candidates = [value for value in (
                    interactive_due, background_due,
                    self.background_next_at if background_index is not None else None,
                ) if value is not None and value > now]
                if candidates:
                    due = max(global_due, min(candidates))
            if priority is None or due > now:
                # New interactive work wakes and supersedes a sleeping broadcast.
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self.wake.wait(), timeout=max(.01, due - now))
                continue
            queue = self.queues[priority]
            queue.rotate(-index)
            future, queued_at, dialog = queue.popleft()
            queue.rotate(index)
            if future.done():
                continue
            now = loop.time()
            self.next_at = now + self.interval
            if priority == "background":
                self.background_next_at = now + self.background_interval
            if dialog is not None:
                # MAX permits two messages per second to one dialog. A little
                # headroom avoids rolling-window and clock-granularity bursts.
                self.dialog_next_at[dialog] = now + .55
            self._grants += 1
            if self._grants % 1024 == 0:
                self.dialog_next_at = {
                    key: value for key, value in self.dialog_next_at.items()
                    if value > now
                }
            self.history.append((now, priority, now - queued_at))
            while self.history and now - self.history[0][0] > 60:
                self.history.popleft()
            future.set_result(None)

    def snapshot(self) -> dict:
        now = asyncio.get_running_loop().time()
        recent = [entry for entry in self.history if now - entry[0] <= 60]
        counts = Counter(entry[1] for entry in recent)
        waits = sorted(entry[2] for entry in recent if entry[1] == "interactive")
        return {
            "total_rps_limit": 1 / self.interval,
            "background_rps_limit": 1 / self.background_interval,
            "grants_60s": dict(counts),
            "waiting": {name: sum(not item[0].done() for item in queue)
                        for name, queue in self.queues.items()},
            "interactive_wait_p95_ms": round(waits[int((len(waits) - 1) * .95)] * 1000, 1) if waits else 0,
            "cooldown_remaining_s": round(max(0, self.cooldown_until - now), 2),
            "dialog_cooldowns": sum(value > now for value in self.dialog_next_at.values()),
        }

    async def close(self) -> None:
        self.worker.cancel()
        with suppress(asyncio.CancelledError):
            await self.worker
        for queue in self.queues.values():
            for future, _, _ in queue:
                future.cancel()


def create_app(rate: float = 28.0, background_rate: float = 5.0) -> web.Application:
    app = web.Application(client_max_size=1024)
    buckets = {}

    async def payload_bucket(request):
        try:
            payload = await request.json()
            key = payload["bucket"]
            if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise web.HTTPBadRequest() from None
        if key not in buckets:
            if len(buckets) >= 16:
                raise web.HTTPServiceUnavailable()
            buckets[key] = Bucket(rate, background_rate)
        return payload, buckets[key]

    async def acquire(request):
        payload, bucket = await payload_bucket(request)
        priority = payload.get("priority", "interactive")
        if not isinstance(priority, str) or priority not in bucket.queues:
            raise web.HTTPBadRequest()
        dialog = payload.get("dialog")
        if dialog is not None and (not isinstance(dialog, str) or
                                   not re.fullmatch(r"-?[0-9]{1,20}", dialog)):
            raise web.HTTPBadRequest()
        future = bucket.enqueue(priority, dialog)
        try:
            while not future.done():
                if request.transport is None or request.transport.is_closing():
                    raise web.HTTPServiceUnavailable()
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(asyncio.shield(future), timeout=.25)
            await future
            return web.json_response({"ok": True})
        finally:
            if not future.done():
                future.cancel()
                bucket.wake.set()

    async def cooldown(request):
        payload, bucket = await payload_bucket(request)
        try:
            seconds = float(payload["seconds"])
            if not 0 <= seconds <= 300:
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise web.HTTPBadRequest() from None
        dialog = payload.get("dialog")
        if dialog is not None and (not isinstance(dialog, str) or
                                   not re.fullmatch(r"-?[0-9]{1,20}", dialog)):
            raise web.HTTPBadRequest()
        bucket.cooldown(seconds, dialog)
        return web.json_response({"ok": True})

    async def health(request):
        return web.json_response({"status": "ok", "buckets": [b.snapshot() for b in buckets.values()]})

    async def cleanup(application):
        await asyncio.gather(*(b.close() for b in buckets.values()))

    app.router.add_post("/acquire", acquire)
    app.router.add_post("/cooldown", cooldown)
    app.router.add_get("/health", health)
    app.on_cleanup.append(cleanup)
    return app


if __name__ == "__main__":
    web.run_app(create_app(float(os.getenv("MAX_TOTAL_RPS", "28")),
                           float(os.getenv("MAX_BACKGROUND_RPS", "5"))),
                host="0.0.0.0", port=8090, access_log=None)
