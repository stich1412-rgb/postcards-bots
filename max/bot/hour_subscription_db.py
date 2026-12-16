"""One durable subscription offer for future new non-paying users."""
import time

from .music_channel_bonus import MUSICAL_CARDS_CHANNEL_ID

MILESTONE = 'new_user_hour_subscription_offer'
QUEUE_MILESTONE = 'new_user_hour_subscription_offer_queue_v1'
DELAY_SECONDS = 3600
MAX_ATTEMPTS = 3
SCHEMA = """
CREATE INDEX IF NOT EXISTS idx_users_hour_offer_created ON users(created_at,user_id);
CREATE TABLE IF NOT EXISTS hour_subscription_offers (
    user_id INTEGER PRIMARY KEY REFERENCES users(user_id),
    due_at INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
      CHECK(status IN ('pending','sending','sent','skipped','unavailable','failed','uncertain')),
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL,
    sent_at INTEGER,
    message_id TEXT,
    last_error TEXT
);
CREATE INDEX IF NOT EXISTS idx_hour_subscription_due
ON hour_subscription_offers(status,next_attempt_at,due_at);
"""


# Keep the migration and the last check before delivery on the same rules.
ELIGIBILITY_EXCLUSIONS = """
   AND NOT EXISTS (SELECT 1 FROM payments p WHERE p.user_id=u.user_id
                   AND (p.credited_at IS NOT NULL OR p.status='succeeded'))
   AND NOT EXISTS (SELECT 1 FROM channel_subscription_rewards r
                   WHERE r.user_id=u.user_id AND r.channel_id=?)
   AND NOT EXISTS (SELECT 1 FROM marketing_opt_outs m WHERE m.user_id=u.user_id)
"""


class HourSubscriptionDatabaseMixin:
    async def initialize_hour_subscription_offer(self, started_at: int | None = None) -> None:
        now = int(time.time())
        async with self._lock:
            db = self._db()
            await db.execute('BEGIN IMMEDIATE')
            try:
                # Keep the activation date on subsequent starts. One migration
                # picks up users created before the queue was installed.
                await db.execute(
                    'INSERT OR IGNORE INTO analytics_milestones(name,started_at) VALUES (?,?)',
                    (MILESTONE, now if started_at is None else started_at),
                )
                migration = await db.execute(
                    'INSERT OR IGNORE INTO analytics_milestones(name,started_at) VALUES (?,?)',
                    (QUEUE_MILESTONE, now),
                )
                if migration.rowcount == 1:
                    await db.execute(
                        """INSERT OR IGNORE INTO hour_subscription_offers(user_id,due_at,updated_at)
                           SELECT u.user_id,u.created_at+?,? FROM users u
                           WHERE u.created_at>=(SELECT started_at FROM analytics_milestones WHERE name=?)
                             AND NOT EXISTS (SELECT 1 FROM hour_subscription_offers o WHERE o.user_id=u.user_id)
                        """ + ELIGIBILITY_EXCLUSIONS,
                        (DELAY_SECONDS, now, MILESTONE, MUSICAL_CARDS_CHANNEL_ID),
                    )
                await db.execute(
                    "UPDATE hour_subscription_offers SET status='uncertain',last_error='restart_after_claim' "
                    "WHERE status='sending'"
                )
                await db.commit()
            except BaseException:
                await db.rollback()
                raise

    async def _enqueue_hour_subscription_offer(self, db, user_id: int, now: int) -> bool:
        """Schedule the first offer inside the transaction that creates the user."""
        cursor = await db.execute(
            """INSERT OR IGNORE INTO hour_subscription_offers(user_id,due_at,updated_at)
               SELECT user_id,created_at+?,? FROM users
               WHERE user_id=? AND created_at>=(SELECT started_at FROM analytics_milestones WHERE name=?)""",
            (DELAY_SECONDS, now, user_id, MILESTONE),
        )

        return cursor.rowcount == 1

    async def next_hour_subscription_offer_at(self) -> int | None:
        row = await (await self._read_db().execute("""
            SELECT MIN(CASE WHEN due_at>next_attempt_at THEN due_at ELSE next_attempt_at END)
            FROM hour_subscription_offers WHERE status='pending'
        """)).fetchone()
        return row[0]

    async def hour_subscription_offer_eligible(self, user_id: int, now: int) -> bool:
        row = await (await self._read_db().execute(
            """SELECT 1 FROM users u
               WHERE u.user_id=? AND u.created_at<=?
                 AND u.created_at>=(SELECT started_at FROM analytics_milestones WHERE name=?)
            """ + ELIGIBILITY_EXCLUSIONS,
            (user_id, now-DELAY_SECONDS, MILESTONE, MUSICAL_CARDS_CHANNEL_ID),
        )).fetchone()
        return row is not None

    async def claim_hour_subscription_offer(self, now: int) -> dict | None:
        async with self._lock:
            db = self._db()
            await db.execute('BEGIN IMMEDIATE')
            try:
                row = await (await db.execute(
                    """UPDATE hour_subscription_offers
                       SET status='sending',attempts=attempts+1,updated_at=?
                       WHERE status='pending' AND user_id=(
                           SELECT user_id FROM hour_subscription_offers
                           WHERE status='pending' AND due_at<=? AND next_attempt_at<=?
                           ORDER BY due_at,user_id LIMIT 1
                       )
                       RETURNING user_id,attempts""",
                    (now, now, now),
                )).fetchone()
                await db.commit()
                return {'user_id': int(row['user_id']), 'attempts': int(row['attempts'])} if row else None
            except BaseException:
                await db.rollback()
                raise

    async def finish_hour_subscription_offer(
        self, user_id: int, status: str, *, message_id: str | None = None,
        error: str | None = None, retry_at: int = 0,
    ) -> None:
        if status not in {'pending','sent','skipped','unavailable','failed','uncertain'}:
            raise ValueError('Invalid hour offer status')
        now=int(time.time())
        async with self._lock:
            db=self._db()
            await db.execute('BEGIN IMMEDIATE')
            try:
                await db.execute(
                    """UPDATE hour_subscription_offers SET status=?,updated_at=?,sent_at=?,
                       message_id=?,last_error=?,next_attempt_at=? WHERE user_id=? AND status='sending'""",
                    (status,now,now if status=='sent' else None,message_id,
                     error[:100] if error else None,retry_at,user_id),
                )
                if status=='sent' and message_id:
                    await db.execute(
                        'INSERT OR IGNORE INTO protected_messages(message_id,user_id,kind,created_at) '
                        "VALUES (?,?,'hour_subscription_offer',?)", (message_id,user_id,now),
                    )
                await db.commit()
            except BaseException:
                await db.rollback()
                raise
