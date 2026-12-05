"""Durable identity for ready MAX photos, independent of webhook JSON variants."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from collections import Counter, deque
import hashlib
import time
from pathlib import PurePath

SCHEMA = """
CREATE TABLE IF NOT EXISTS inbound_photo_receipts (
    source_key TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    event_key TEXT NOT NULL,
    source_created_at INTEGER,
    received_at INTEGER NOT NULL,
    completed_at INTEGER,
    generation_id TEXT
);
"""
SCHEMA += """
CREATE TABLE IF NOT EXISTS document_photo_messages (
    source_key TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    received_at INTEGER NOT NULL,
    png_count INTEGER NOT NULL,
    jpeg_count INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_document_photo_messages_time
ON document_photo_messages(received_at);
"""


def document_image_format(attachment):
    if not isinstance(attachment, dict) or attachment.get('type') != 'file':
        return None
    # MAX FileAttachment carries filename beside payload (not inside its URL).
    payload = attachment.get('payload')
    payload = payload if isinstance(payload, dict) else {}
    name = attachment.get('filename') or payload.get('filename')
    if not isinstance(name, str):
        return None
    suffix = PurePath(name.strip()).suffix.lower()
    return {'.png': 'png', '.jpg': 'jpeg', '.jpeg': 'jpeg'}.get(suffix)


def is_photo_attachment(attachment):
    return (isinstance(attachment, dict) and
            (attachment.get('type') in {'image', 'photo'} or
             document_image_format(attachment) is not None))


def document_image_counts(update):
    return Counter(fmt for a in ((update.get('message') or {}).get('body') or {}).get('attachments') or []
                   if (fmt := document_image_format(a)) is not None)


MAX_TRANSPORT_DELAY_MS = 10 * 60 * 1000
_current_photo = ContextVar('current_photo_input', default=None)
_events = deque()


@dataclass(frozen=True)
class PhotoInput:
    source_key: str
    user_id: int
    event_key: str
    source_created_at: int | None
    received_at: int

    @property
    def stale(self):
        # Local queue age is intentionally absent: only transport delay matters.
        return (self.source_created_at is not None and
                self.received_at - self.source_created_at > MAX_TRANSPORT_DELAY_MS)


class DuplicatePhotoAdmission(Exception):
    pass


def photo_input(update, event_key, received_at_ms):
    if update.get('update_type') != 'message_created':
        return None
    message = update.get('message') or {}
    sender = message.get('sender') or {}
    body = message.get('body') or {}
    images = [a for a in body.get('attachments') or []
              if is_photo_attachment(a)]
    if not images or sender.get('is_bot') or not sender.get('user_id') or not body.get('mid'):
        return None
    raw = message.get('timestamp') or update.get('timestamp')
    try:
        created_at = int(raw) if raw is not None else None
    except (ValueError, TypeError, OverflowError):
        created_at = None
    key = hashlib.sha256(f"max-photo:{int(sender['user_id'])}:{body['mid']}".encode()).hexdigest()
    return PhotoInput(key, int(sender['user_id']), event_key, created_at, received_at_ms)


def photos_ready(update):
    message = update.get('message') or {}
    images = [a for a in (message.get('body') or {}).get('attachments') or []
              if is_photo_attachment(a)]
    # Don't consume an incomplete album or the token-only notification. Its next
    # envelope can carry usable URLs under the same stable message ID.
    return all(isinstance((a.get('payload') or {}).get('url'), str)
               and (a.get('payload') or {}).get('url') for a in images)


@contextmanager
def photo_input_context(source):
    token = _current_photo.set(source)
    try:
        yield
    finally:
        _current_photo.reset(token)


def note_photo_input(kind):
    _events.append((time.monotonic(), kind))


def photo_input_stats():
    cutoff = time.monotonic() - 60
    while _events and _events[0][0] < cutoff:
        _events.popleft()
    counts = Counter(kind for _, kind in _events)
    return {f'photo_input_{kind}_60s': counts[kind]
            for kind in ('duplicate', 'stale', 'not_ready', 'document_message')}


class PhotoInputDatabaseMixin:
    async def record_document_photo_message(self, source, counts):
        async with self._lock:
            db = self._db()
            try:
                cursor = await db.execute("""INSERT OR IGNORE INTO document_photo_messages
                    (source_key,user_id,received_at,png_count,jpeg_count)
                    VALUES (?,?,?,?,?)""", (source.source_key,source.user_id,
                    source.received_at // 1000,counts.get('png',0),counts.get('jpeg',0)))
                inserted = cursor.rowcount == 1
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
        if inserted:
            note_photo_input('document_message')

    async def document_photo_stats(self, since, until):
        async with self._lock:
            row = await (await self._db().execute("""SELECT COUNT(*) AS messages,
                COUNT(DISTINCT user_id) AS users,
                COALESCE(SUM(png_count),0) AS png,
                COALESCE(SUM(jpeg_count),0) AS jpeg
                FROM document_photo_messages WHERE received_at>=? AND received_at<?""",
                (since, until))).fetchone()
            return dict(row)

    async def claim_photo_input(self, source):
        async with self._lock:
            db = self._db()
            try:
                await db.execute('BEGIN IMMEDIATE')
                await db.execute("""INSERT OR IGNORE INTO inbound_photo_receipts
                    (source_key,user_id,event_key,source_created_at,received_at)
                    SELECT ?,?,?,?,? WHERE NOT EXISTS (
                        SELECT 1 FROM photo_input_archived_keys WHERE source_key=?
                    )""", (source.source_key, source.user_id,
                    source.event_key, source.source_created_at, source.received_at, self._stored_digest(source.source_key)))
                row = await (await db.execute("""SELECT event_key,completed_at,generation_id
                    FROM inbound_photo_receipts WHERE source_key=?""", (source.source_key,))).fetchone()
                owned = (row is not None and row['event_key'] == source.event_key
                         and row['completed_at'] is None and row['generation_id'] is None)
                await db.commit()
                return owned
            except BaseException:
                await db.rollback()
                raise

    async def finish_photo_input(self, source, *, success):
        async with self._lock:
            db = self._db()
            if success:
                await db.execute("""UPDATE inbound_photo_receipts SET completed_at=?
                    WHERE source_key=? AND event_key=?""",
                    (int(time.time()), source.source_key, source.event_key))
            else:
                # A committed debit is never released for another admission.
                await db.execute("""DELETE FROM inbound_photo_receipts
                    WHERE source_key=? AND event_key=? AND generation_id IS NULL
                    AND completed_at IS NULL""", (source.source_key, source.event_key))
            await db.commit()


async def record_photo_admission(db, user_id, generation_id):
    """Called in the SAME transaction as the debit and generation INSERT."""
    source = _current_photo.get()
    if source is None:
        return
    if source.user_id != user_id:
        raise ValueError('Photo source owner does not match generation owner')
    cursor = await db.execute("""UPDATE inbound_photo_receipts SET generation_id=?
        WHERE source_key=? AND user_id=? AND event_key=? AND generation_id IS NULL
        AND completed_at IS NULL""", (generation_id, source.source_key, user_id, source.event_key))
    if cursor.rowcount != 1:
        raise DuplicatePhotoAdmission('Photo input already admitted or completed')
