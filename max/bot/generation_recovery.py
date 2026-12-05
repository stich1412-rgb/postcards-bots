"""Durable, idempotent compensation and accepted-provider-task recovery.

Only filesystem I/O runs in threads. Database operations retain the bot's shared
connection lock. These journals never contain photos, prompts or credentials.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
import re
import tempfile

log = logging.getLogger(__name__)
_ID = re.compile(r'[A-Za-z0-9_-]{1,160}\Z')


async def wait_uninterrupted(awaitable):
    """Finish a known critical operation while already handling cancellation."""
    task = asyncio.ensure_future(awaitable)
    while True:
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.done():
                return task.result()


async def _io(function, *args):
    task = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # Do not leave an unowned background file write racing with recovery.
        await wait_uninterrupted(task)
        raise


def _path(database_path, category, kind, generation_id):
    if category not in {'refunds', 'video_submissions'} or kind not in {'image', 'video'}:
        raise ValueError('Invalid recovery journal category')
    if not isinstance(generation_id, str) or not _ID.fullmatch(generation_id):
        raise ValueError('Invalid recovery generation ID')
    return Path(database_path).parent / 'generation_recovery' / category / f'{kind}-{generation_id}.json'


def _sync(path):
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write(path, payload):
    path.parent.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    _sync(path.parent.parent.parent)
    _sync(path.parent.parent)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                         prefix='.recovery-', delete=False) as stream:
            temporary = stream.name
            os.chmod(temporary, 0o600)
            json.dump(payload, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        temporary = None
        _sync(path.parent)
    finally:
        if temporary:
            Path(temporary).unlink(missing_ok=True)


def _read(path, kind, generation_id):
    try:
        with path.open() as stream:
            payload = json.load(stream)
    except FileNotFoundError:
        return None
    if (not isinstance(payload, dict) or payload.get('version') != 1
            or payload.get('kind') != kind or payload.get('generation_id') != generation_id):
        raise ValueError('Recovery journal identity mismatch')
    return payload


def _remove(path):
    path.unlink(missing_ok=True)
    _sync(path.parent)


async def persist_failure_intent(database_path, kind, generation_id, error, *, missing_ok=False):
    await _io(_write, _path(database_path, 'refunds', kind, generation_id), {
        'version': 1, 'kind': kind, 'generation_id': generation_id,
        'error': str(error or 'Generation failed')[:500], 'missing_ok': bool(missing_ok),
    })


def failure_intent_exists(database_path, kind, generation_id):
    return _path(database_path, 'refunds', kind, generation_id).is_file()


async def apply_failure_intent(db, kind, generation_id, *, fallback=None):
    path = _path(db.path, 'refunds', kind, generation_id)
    try:
        payload = await _io(_read, path, kind, generation_id)
    except OSError:
        if fallback is None:
            raise
        payload = None
    journal_present = payload is not None
    payload = payload if journal_present else fallback
    if payload is None:
        return True
    from .delivery_receipts import delivery_receipt_exists
    if await _io(delivery_receipt_exists, db.path, kind, generation_id):
        return False  # A confirmed/ambiguous send always takes precedence.
    row = await db.generation_recovery_state(kind, generation_id)
    if row is None:
        if not payload.get('missing_ok'):
            return False  # A reservation with an unresolved COMMIT may appear later.
    elif row['status'] in {'succeeded', 'failed'}:
        pass
    elif row['delivery_uncertain']:
        return False
    else:
        if kind == 'image':
            await db.complete_generation(generation_id, False, payload['error'])
        else:
            await db.complete_video_generation(generation_id, False, error=payload['error'])
        row = await db.generation_recovery_state(kind, generation_id)
        if row is None or row['status'] not in {'succeeded', 'failed'}:
            return False
    if journal_present:
        await _io(_remove, path)
    return True


async def refund_failed_generation(db, kind, generation_id, error):
    # Persist before the first database attempt; a failed write/ACK cannot lose
    # the compensation request. The normal completion transaction is idempotent.
    try:
        await persist_failure_intent(db.path, kind, generation_id, error)
    except OSError:
        # A failed journal write must not prevent an available primary DB from
        # completing the refund. Still honor all delivery/uncertainty guards.
        log.exception('Refund journal unavailable; applying directly kind=%s id=%s', kind, generation_id)
        return await apply_failure_intent(db, kind, generation_id, fallback={
            'error': str(error or 'Generation failed')[:500], 'missing_ok': False,
        })
    try:
        return await apply_failure_intent(db, kind, generation_id)
    except Exception:
        log.exception('Generation refund deferred; durable intent retained kind=%s id=%s', kind, generation_id)
        return False


async def persist_video_submission(database_path, video_id, provider_task_id):
    if not isinstance(provider_task_id, str) or not _ID.fullmatch(provider_task_id):
        raise ValueError('Invalid accepted video task ID')
    await _io(_write, _path(database_path, 'video_submissions', 'video', video_id), {
        'version': 1, 'kind': 'video', 'generation_id': video_id,
        'provider_task_id': provider_task_id,
    })


async def saved_video_submission(database_path, video_id):
    payload = await _io(_read, _path(database_path, 'video_submissions', 'video', video_id), 'video', video_id)
    if payload is None:
        return None
    task_id = payload.get('provider_task_id')
    if not isinstance(task_id, str) or not _ID.fullmatch(task_id):
        raise ValueError('Invalid journaled video task ID')
    return task_id


async def apply_video_submission(db, video_id):
    path = _path(db.path, 'video_submissions', 'video', video_id)
    task_id = await saved_video_submission(db.path, video_id)
    if task_id is None:
        return True
    row = await db.generation_recovery_state('video', video_id)
    if row is None:
        return False
    if row['provider_task_id'] not in {None, task_id}:
        raise ValueError('Conflicting accepted video task IDs')
    if row['provider_task_id'] is None or row['status'] not in {'succeeded', 'failed'}:
        await db.mark_video_submitted(video_id, task_id)
        row = await db.generation_recovery_state('video', video_id)
        if row is None or row['provider_task_id'] != task_id:
            return False
    await _io(_remove, path)
    return True


async def replay_generation_recovery(db):
    # Accepted task IDs are restored before refunds and before video dispatch.
    root = Path(db.path).parent / 'generation_recovery'
    for category in ('video_submissions', 'refunds'):
        paths = await _io(lambda: sorted((root / category).glob('*.json')))
        for path in paths:
            kind, separator, generation_id = path.stem.partition('-')
            if not separator or path != _path(db.path, category, kind, generation_id):
                raise ValueError('Invalid recovery journal filename')
            try:
                if category == 'video_submissions':
                    await apply_video_submission(db, generation_id)
                else:
                    await apply_failure_intent(db, kind, generation_id)
            except Exception:
                # One bad item must not starve unrelated users' refunds.
                log.exception('Generation recovery deferred kind=%s id=%s category=%s', kind, generation_id, category)
