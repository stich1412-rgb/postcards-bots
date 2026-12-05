"""Wake committed inbox work immediately; aggregate callback timings only."""
from __future__ import annotations

import asyncio
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
import json
import math
import time


class InboxWakeup:
    """Single-loop, one-waiter notification with no check/wait lost wakeup.

    One shared fallback wakes a single worker for persisted retries becoming
    due and for work committed without an immediate wakeup.
    """
    def __init__(self):
        self.revision = 0
        self._waiters = deque()

    def notify(self):
        self.revision += 1
        while self._waiters:
            future = self._waiters.popleft()
            if not future.done():
                future.set_result(None)
                break

    async def wait(self, revision):
        if revision != self.revision:
            return
        future = asyncio.get_running_loop().create_future()
        self._waiters.append(future)
        try:
            await future
        finally:
            try:
                self._waiters.remove(future)
            except ValueError:
                pass

    async def poll_due_retries(self, *, interval=1.0):
        while True:
            await asyncio.sleep(interval)
            self.notify()


_current_callback = ContextVar('callback_timing', default=None)
_MENU = {'main_menu', 'create_card', 'balance', 'referral', 'support', 'creation_back'}


def record_callback_reply(user_id):
    """First confirmed menu/message response, excluding ACK-only/background I/O."""
    current = _current_callback.get()
    if (current is not None and current['owner'] is asyncio.current_task()
            and current['user_id'] == user_id and current['reply_ms'] is None):
        current['reply_ms'] = (time.monotonic() - current['started']) * 1000


class WebhookTimings:
    def __init__(self):
        self._samples = deque(maxlen=2048)

    @contextmanager
    def observe(self, item):
        try:
            update = json.loads(item['payload'])
            eligible = (update.get('update_type') == 'message_callback'
                        and int(item['attempts']) == 1)
            callback = update.get('callback') or {}
            user_id = int((callback.get('user') or {}).get('user_id') or 0)
            kind = 'menu' if callback.get('payload') in _MENU else 'other'
            queue_ms = max(0.0, (time.time_ns() - int(item['received_at'])) / 1e6)
        except (KeyError, TypeError, ValueError, AttributeError):
            eligible = False  # Diagnostics never replace normal poison-event handling.
        if not eligible:
            yield
            return
        started = time.monotonic()
        current = {'owner': asyncio.current_task(), 'user_id': user_id,
                   'started': started, 'reply_ms': None}
        token = _current_callback.set(current)
        try:
            yield
        finally:
            _current_callback.reset(token)
            first = current['reply_ms']
            self._samples.append((time.monotonic(), kind, queue_ms,
                                  queue_ms + first if first is not None else None,
                                  (time.monotonic() - started) * 1000))

    def snapshot(self):
        cutoff = time.monotonic() - 60
        while self._samples and self._samples[0][0] < cutoff:
            self._samples.popleft()
        result = {}
        for kind in ('menu', 'other'):
            rows = [s for s in self._samples if s[1] == kind]
            result[kind] = {'count': len(rows)}
            for column, name in ((2, 'queue_ms'), (3, 'first_reply_ms'), (4, 'handler_ms')):
                values = sorted(s[column] for s in rows if s[column] is not None)
                result[kind][name] = ({'count': len(values),
                    'p50': round(values[(len(values)-1)//2], 2),
                    'p95': round(values[max(0, math.ceil(len(values)*.95)-1)], 2),
                    'max': round(values[-1], 2)} if values else {'count': 0})
        return result
