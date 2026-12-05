"""Durable compensation and notification delivery state, without message content."""
from __future__ import annotations

import json
import re
import time


UNCONFIRMED_DELIVERY_GRACE_SECONDS = 15 * 60

DELIVERY_RECOVERY_SCHEMA = """
CREATE TABLE IF NOT EXISTS generation_delivery_compensations (
    generation_id TEXT PRIMARY KEY REFERENCES generations(generation_id),
    cost INTEGER NOT NULL,
    free_amount INTEGER NOT NULL,
    manual_amount INTEGER NOT NULL,
    receipt_json TEXT NOT NULL,
    compensated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS photo_dislike_notification_deliveries (
    user_id INTEGER NOT NULL,
    claim_key TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('sending','sent','retry','unavailable','unknown')),
    attempted_at INTEGER NOT NULL,
    finished_at INTEGER,
    error_code TEXT,
    PRIMARY KEY(user_id, claim_key),
    FOREIGN KEY(user_id, claim_key) REFERENCES photo_dislike_claims(user_id, claim_key)
);
"""


class DeliveryRecoveryDatabaseMixin:
    async def compensate_unconfirmed_generations(self, *, exclude_generation_ids=frozenset(),
                                                now: int | None = None) -> int:
        """Return held credits once after the grace period; never replay the send.

        This is compensation for an uncertain outcome, not proof of non-delivery.
        Preserve the original intent in the ledger and all three credit buckets.
        Accepted deliveries and jobs still owned by a worker are ineligible.
        """
        now = int(time.time()) if now is None else now
        count = 0
        for candidate in self.generation_receipts.pending():
            gid = candidate['generation_id']
            if (gid in exclude_generation_ids or candidate.get('state') != 'intent'
                    or int(candidate['delivered_at']) > now - UNCONFIRMED_DELIVERY_GRACE_SECONDS):
                continue
            async with self._lock:
                db = self._db()
                try:
                    await db.execute('BEGIN IMMEDIATE')
                    suffix = ' FOR UPDATE' if self.is_postgres else ''
                    row = await (await db.execute(
                        'SELECT status,user_id,cost,used_free_bonus,used_manual_bonus '
                        'FROM generations WHERE generation_id=?' + suffix, (gid,),
                    )).fetchone()
                    receipt = self.generation_receipts.get(gid)
                    if row is None or row['status'] != 'processing':
                        await db.rollback()
                        if row is not None and row['status'] == 'failed':
                            settled = await (await db.execute(
                                'SELECT 1 FROM generation_delivery_compensations WHERE generation_id=?',
                                (gid,),
                            )).fetchone()
                            if settled and receipt == candidate:
                                self._discard_generation_receipt(gid)
                        continue
                    accepted = await (await db.execute(
                        "SELECT 1 FROM safety_audit_events WHERE generation_id=? "
                        "AND event='delivery_accepted' LIMIT 1", (gid,),
                    )).fetchone()
                    if accepted or receipt != candidate:
                        await db.rollback()
                        continue
                    inserted = await db.execute(
                        'INSERT OR IGNORE INTO generation_delivery_compensations '
                        '(generation_id,cost,free_amount,manual_amount,receipt_json,compensated_at) '
                        'VALUES (?,?,?,?,?,?)',
                        (gid, row['cost'], row['used_free_bonus'], row['used_manual_bonus'],
                         json.dumps(receipt, sort_keys=True), now),
                    )
                    if inserted.rowcount != 1:
                        await db.rollback()
                        continue
                    await db.execute(
                        'UPDATE users SET balance=balance+?,free_bonus_balance=free_bonus_balance+?, '
                        'manual_bonus_balance=manual_bonus_balance+?,updated_at=? WHERE user_id=?',
                        (row['cost'], row['used_free_bonus'], row['used_manual_bonus'], now, row['user_id']),
                    )
                    await db.execute(
                        "UPDATE generations SET status='failed',error='DeliveryUnconfirmedCompensated',"
                        'completed_at=? WHERE generation_id=?', (now, gid),
                    )
                    await db.commit()
                    count += 1
                    self._discard_generation_receipt(gid)
                except BaseException:
                    await db.rollback()
                    raise
        return count

    async def recover_photo_dislike_notifications(self) -> None:
        """An interrupted or legacy POST must not be resent without evidence."""
        async with self._lock:
            db = self._db()
            try:
                await db.execute('BEGIN IMMEDIATE')
                now = int(time.time())
                await db.execute(
                    'INSERT INTO photo_dislike_notification_deliveries '
                    '(user_id,claim_key,state,attempted_at,finished_at,error_code) '
                    "SELECT user_id,claim_key,'unknown',last_attempt_at,?,'legacy_attempt_unconfirmed' "
                    'FROM photo_dislike_claims WHERE notified_at IS NULL AND last_attempt_at>0 '
                    'ON CONFLICT(user_id,claim_key) DO NOTHING', (now,),
                )
                await db.execute(
                    "UPDATE photo_dislike_notification_deliveries SET state='unknown',finished_at=?,"
                    "error_code='interrupted_send' WHERE state='sending'", (now,),
                )
                await db.commit()
            except BaseException:
                await db.rollback()
                raise

    async def finish_photo_dislike_notification(self, user_id: int, claim_key: str,
                                               state: str, error_code: str) -> None:
        if state not in {'retry', 'unavailable', 'unknown'}:
            raise ValueError('Invalid notification state')
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,79}', error_code):
            raise ValueError('Invalid notification error code')
        async with self._lock:
            await self._db().execute(
                'UPDATE photo_dislike_notification_deliveries SET state=?,finished_at=?,error_code=? '
                "WHERE user_id=? AND claim_key=? AND state='sending'",
                (state, int(time.time()), error_code, user_id, claim_key),
            )
            await self._db().commit()
