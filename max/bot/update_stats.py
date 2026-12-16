"""Per-minute diagnostics of webhook handling: where the time of one update goes.

One line a minute is written to the log:

    WEBHOOK_STATS {"updates": {...}, "routes": {...}}

For every update type: how long it waited in the inbox, how long the handler
ran, how many MAX API calls it made, how long those calls waited for a limiter
slot and how long MAX took to answer. Diagnostics only: any error here is
swallowed and never changes how an update is handled.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
import json
import logging
import math
import time

log = logging.getLogger(__name__)

_current: ContextVar[dict | None] = ContextVar('update_stats', default=None)
_rows: list[tuple] = []
_routes: dict[str, list[float]] = {}
_MAX_ROWS = 200_000


def note_api(route: str, wait_s: float, http_s: float) -> None:
    """Called by the MAX client once per API request."""
    try:
        bucket = _routes.setdefault(route, [0, 0.0, 0.0])
        bucket[0] += 1
        bucket[1] += wait_s
        bucket[2] += http_s
        current = _current.get()
        if current is not None and current['owner'] is asyncio.current_task():
            current['calls'] += 1
            current['wait'] += wait_s
            current['http'] += http_s
    except Exception:
        pass


@contextmanager
def observe(item):
    try:
        update = json.loads(item['payload'])
        kind = str(update.get('update_type') or 'unknown')
        if kind == 'message_created':
            message = update.get('message') or {}
            attachments = (message.get('body') or {}).get('attachments') or []
            kind = 'message_photo' if attachments else 'message_text'
        queue_ms = max(0.0, (time.time_ns() - int(item['received_at'])) / 1e6)
        current = {'owner': asyncio.current_task(), 'calls': 0, 'wait': 0.0, 'http': 0.0}
    except Exception:
        yield
        return
    token = _current.set(current)
    started = time.monotonic()
    try:
        yield
    finally:
        _current.reset(token)
        if len(_rows) < _MAX_ROWS:
            _rows.append((kind, queue_ms, (time.monotonic() - started) * 1000,
                          current['calls'], current['wait'] * 1000, current['http'] * 1000))


def _dist(values):
    values = sorted(values)
    return {'p50': round(values[(len(values) - 1) // 2]),
            'p95': round(values[max(0, math.ceil(len(values) * .95) - 1)]),
            'max': round(values[-1])}


def flush() -> dict:
    rows, routes = _rows[:], {key: value[:] for key, value in _routes.items()}
    _rows.clear()
    _routes.clear()
    updates = {}
    for kind in sorted({row[0] for row in rows}):
        group = [row for row in rows if row[0] == kind]
        count = len(group)
        updates[kind] = {
            'n': count,
            'queue_ms': _dist([row[1] for row in group]),
            'handler_ms': _dist([row[2] for row in group]),
            'api_calls_avg': round(sum(row[3] for row in group) / count, 2),
            'limiter_wait_ms': _dist([row[4] for row in group]),
            'max_http_ms': _dist([row[5] for row in group]),
            # Handler time not spent on MAX: database, files, other services.
            'other_ms_avg': round(sum(max(0.0, row[2] - row[4] - row[5]) for row in group) / count),
        }
    return {
        'updates': updates,
        'routes': {route: {'n': int(n), 'wait_ms_avg': round(wait * 1000 / n),
                           'http_ms_avg': round(http * 1000 / n)}
                   for route, (n, wait, http) in sorted(routes.items()) if n},
    }


async def log_loop(interval: float = 60.0) -> None:
    while True:
        await asyncio.sleep(interval)
        try:
            summary = flush()
            if summary['updates'] or summary['routes']:
                log.info('WEBHOOK_STATS %s', json.dumps(summary, ensure_ascii=False, separators=(',', ':')))
        except Exception:
            log.exception('Webhook statistics failed')
