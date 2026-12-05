"""Durable ownership and fair retries for customer/admin payment notifications."""
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS payment_delivery_attempts (
    kind TEXT NOT NULL,
    order_id TEXT NOT NULL REFERENCES payments(order_id),
    recipient INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    PRIMARY KEY(kind,order_id,recipient)
);
"""


class PaymentDeliveryMixin:
    async def claim_payment_delivery(self, kind, order_id, recipient):
        async with self._lock:
            db = self._db()
            try:
                await db.execute('BEGIN IMMEDIATE')
                await db.execute('''INSERT OR IGNORE INTO payment_delivery_attempts
                    (kind,order_id,recipient) VALUES (?,?,?)''', (kind,order_id,recipient))
                cursor = await db.execute('''UPDATE payment_delivery_attempts
                    SET status='sending',attempts=attempts+1
                    WHERE kind=? AND order_id=? AND recipient=?
                    AND status='pending' AND next_attempt_at<=?''',
                    (kind,order_id,recipient,int(time.time())))
                await db.commit()
                return cursor.rowcount == 1
            except BaseException:
                await db.rollback()
                raise

    async def finish_payment_delivery(self, kind, order_id, recipient, status, error=None):
        async with self._lock:
            db = self._db()
            try:
                await db.execute('''UPDATE payment_delivery_attempts SET status=?,
                    next_attempt_at=?+CASE WHEN attempts>10 THEN 3600 ELSE 30*attempts*attempts END,last_error=?
                    WHERE kind=? AND order_id=? AND recipient=? AND status='sending' ''',
                    (status,int(time.time()),str(error)[:120] if error else None,kind,order_id,recipient))
                await db.commit()
            except BaseException:
                await db.rollback()
                raise

    async def remember_checkout_card(self, user_id, message_id):
        async with self._lock:
            db = self._db()
            try:
                await db.execute('''INSERT INTO checkout_cards(user_id,message_id,updated_at) VALUES (?,?,?)
                    ON CONFLICT(user_id) DO UPDATE SET message_id=excluded.message_id,updated_at=excluded.updated_at''',
                    (user_id,message_id,int(time.time())))
                await db.commit()
            except BaseException:
                await db.rollback()
                raise

    async def last_checkout_card(self, user_id):
        row = await (await self._db().execute(
            'SELECT message_id FROM checkout_cards WHERE user_id=? AND updated_at>?',
            (user_id,int(time.time())-3600))).fetchone()
        return row['message_id'] if row else None

SCHEMA += """
CREATE TABLE IF NOT EXISTS checkout_cards (
    user_id INTEGER PRIMARY KEY REFERENCES users(user_id),
    message_id TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);
"""
