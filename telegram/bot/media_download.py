"""Bounded, credential-free GETs of existing provider files; never generation POSTs."""
from __future__ import annotations
import asyncio
import logging
import statistics
import time
import weakref
from contextlib import asynccontextmanager
from collections import deque
from pathlib import Path
import aiohttp

log = logging.getLogger(__name__)
CONCURRENCY = 100
IMAGE_RESERVE = 70
ATTEMPTS = 3
_KINDS = ('image', 'video')
_gates = weakref.WeakKeyDictionary()
_counts = {kind: {'active': 0, 'waiting': 0, 'successes': 0, 'retries': 0,
                  'failures': 0} for kind in _KINDS}
_events = deque(maxlen=8192)
_wait_times = deque(maxlen=8192)
_limit_file: Path | None = None
_last_read = float('-inf')
_limit_override: int | None = None
_download_session: aiohttp.ClientSession | None = None


class MediaDownloadDeferred(RuntimeError):
    """An existing file could not be fully fetched; no MAX message was attempted."""


def configure_limit_file(path: Path) -> None:
    """Read an optional private operator override without restarting workers."""
    global _limit_file, _last_read, _limit_override
    _limit_file = path
    _last_read = float('-inf')
    _limit_override = None


def _capacity() -> int:
    global _last_read, _limit_override
    now = time.monotonic()
    if _limit_file is not None and now - _last_read >= 1:
        _last_read = now
        try:
            with _limit_file.open() as stream:
                requested = int(stream.read(8).strip())
            if requested in (8, 12, 16, 100):
                _limit_override = requested
        except FileNotFoundError:
            _limit_override = None
        except (OSError, ValueError):
            pass
    return _limit_override or CONCURRENCY


def configure_download_session(session: aiohttp.ClientSession) -> None:
    global _download_session
    _download_session = session


def media_session(default: aiohttp.ClientSession) -> aiohttp.ClientSession:
    if _download_session is None or _download_session.closed:
        return default
    return _download_session


def _image_reserve(capacity: int) -> int:
    return IMAGE_RESERVE if capacity == 100 else min(3, capacity)


class _DownloadGate:
    def __init__(self):
        self.active = dict.fromkeys(_KINDS, 0)
        self.waiting = deque()

    def dispatch(self) -> None:
        capacity = _capacity()
        while self.waiting and sum(self.active.values()) < capacity:
            ticket = self.waiting[0]
            if self.active['image'] < _image_reserve(capacity):
                ticket = next((item for item in self.waiting if item[0] == 'image'), ticket)
            self.waiting.remove(ticket)
            kind, future, queued_at = ticket
            _counts[kind]['waiting'] -= 1
            if future.cancelled():
                continue
            self.active[kind] += 1
            _counts[kind]['active'] += 1
            now = time.monotonic()
            _wait_times.append((now, kind, now - queued_at))
            future.set_result(None)

    async def take(self, kind: str) -> None:
        future = asyncio.get_running_loop().create_future()
        ticket = (kind, future, time.monotonic())
        self.waiting.append(ticket)
        _counts[kind]['waiting'] += 1
        self.dispatch()
        try:
            await future
        except asyncio.CancelledError:
            if future.done() and not future.cancelled():
                self.release(kind)
            elif ticket in self.waiting:
                self.waiting.remove(ticket)
                _counts[kind]['waiting'] -= 1
            raise

    def release(self, kind: str) -> None:
        self.active[kind] -= 1
        _counts[kind]['active'] -= 1
        self.dispatch()


@asynccontextmanager
async def download_slot(kind: str = 'video'):
    if kind not in _KINDS:
        raise ValueError('Unknown media kind')
    loop = asyncio.get_running_loop()
    gate = _gates.get(loop)
    if gate is None:
        gate = _DownloadGate()
        _gates[loop] = gate
    await gate.take(kind)
    try:
        yield
    finally:
        gate.release(kind)


def stats():
    capacity = _capacity()
    try:
        gate = _gates.get(asyncio.get_running_loop())
    except RuntimeError:
        gate = None
    if gate is not None:
        gate.dispatch()  # Pick up a raised capacity even when there are only waiters.
    since = time.monotonic() - 60
    kinds = {}
    for kind, counts in _counts.items():
        waits = [elapsed for timestamp, label, elapsed in _wait_times if timestamp >= since and kind == label]
        kinds[kind] = {**counts,
            'wait_p50_seconds_60s': round(statistics.median(waits), 3) if waits else None,
            'events_60s': {name: sum(timestamp >= since and event == name and label == kind
                                    for timestamp, event, label in _events)
                           for name in ('success', 'retry', 'failure')}}
    return {'concurrency': capacity, 'image_reserve': _image_reserve(capacity),
            **{name: sum(values[name] for values in kinds.values()) for name in _counts['image']},
            'events_60s': {name: sum(values['events_60s'][name] for values in kinds.values())
                           for name in ('success', 'retry', 'failure')},
            'by_kind': kinds}


def event(name: str, kind: str = 'video') -> None:
    _events.append((time.monotonic(), name, kind))
    counter = {'success': 'successes', 'retry': 'retries', 'failure': 'failures'}[name]
    _counts[kind][counter] += 1


async def download_file(session, url: str, path: Path, *, max_bytes: int):
    """Restart an interrupted GET from byte zero; never append partial data."""
    for attempt in range(ATTEMPTS):
        try:
            async with download_slot():
                received = 0
                async with media_session(session).get(url, timeout=aiohttp.ClientTimeout(total=90, sock_connect=12, sock_read=25),
                                       headers={'Accept-Encoding':'identity'}, auto_decompress=False) as response:
                    if response.status != 200:
                        # A stale/temporarily inaccessible known URL stays a ready
                        # result too. The caller must not recreate its provider job.
                        raise MediaDownloadDeferred(f'Media source HTTP {response.status}')
                    expected = int(response.headers.get('Content-Length', '0') or 0)
                    if expected > max_bytes:
                        raise MediaDownloadDeferred('Media source exceeds configured size limit')
                    with path.open('wb') as output:
                        async for chunk in response.content.iter_chunked(256 * 1024):
                            received += len(chunk)
                            if received > max_bytes:
                                raise MediaDownloadDeferred('Media source exceeds configured size limit')
                            output.write(chunk)
                    if not received or (expected and received != expected):
                        raise MediaDownloadDeferred('Media source returned an incomplete file')
                event('success')
                return received
        except asyncio.CancelledError:
            path.unlink(missing_ok=True)
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError, MediaDownloadDeferred, ValueError, OSError) as exc:
            path.unlink(missing_ok=True)
            if attempt + 1 == ATTEMPTS:
                event('failure')
                # Do not log private URLs, query strings or source bytes.
                raise MediaDownloadDeferred('Existing media download deferred: '+type(exc).__name__) from None
            event('retry')
            log.warning('Existing media GET retry attempt=%s reason=%s', attempt+1, type(exc).__name__)
            await asyncio.sleep(2 ** attempt)
