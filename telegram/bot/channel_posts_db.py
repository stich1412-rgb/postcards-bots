from __future__ import annotations

import time
from typing import Any


CHANNEL_POST_SCHEMA = """
CREATE TABLE IF NOT EXISTS channel_subscription_bonuses (
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    channel_id INTEGER NOT NULL,
    credited_at INTEGER NOT NULL,
    PRIMARY KEY(user_id, channel_id)
);

CREATE TABLE IF NOT EXISTS channel_posts (
    code TEXT PRIMARY KEY,
    creator_id INTEGER NOT NULL REFERENCES users(user_id),
    description TEXT NOT NULL,
    image_file TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('draft','publishing','published','uncertain')),
    channel_message_id TEXT,
    channel_url TEXT,
    created_at INTEGER NOT NULL,
    published_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_channel_posts_creator
ON channel_posts(creator_id, created_at);

CREATE TABLE IF NOT EXISTS channel_post_visits (
    event_key TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    post_code TEXT NOT NULL REFERENCES channel_posts(code),
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_channel_post_visits_user_post_time
ON channel_post_visits(user_id, post_code, created_at);

CREATE TABLE IF NOT EXISTS channel_post_generations (
    generation_id TEXT PRIMARY KEY REFERENCES generations(generation_id),
    post_code TEXT NOT NULL REFERENCES channel_posts(code)
);
CREATE INDEX IF NOT EXISTS idx_channel_post_generations_post
ON channel_post_generations(post_code);
"""


class ChannelPostsDatabaseMixin:
    async def claim_channel_subscription_bonus(self, user_id: int, channel_id: int) -> dict:
        """Credit one ordinary bonus per Telegram user/channel, across retries."""
        now = int(time.time())
        async with self._lock:
            db = self._db()
            await db.execute('BEGIN IMMEDIATE')
            try:
                cursor = await db.execute(
                    """INSERT INTO channel_subscription_bonuses(user_id,channel_id,credited_at)
                       VALUES (?,?,?) ON CONFLICT(user_id,channel_id) DO NOTHING""",
                    (user_id, channel_id, now),
                )
                granted = cursor.rowcount == 1
                if granted:
                    await db.execute(
                        """UPDATE users SET balance=balance+1,
                           free_bonus_balance=free_bonus_balance+1,updated_at=? WHERE user_id=?""",
                        (now, user_id),
                    )
                row = await (await db.execute(
                    'SELECT balance FROM users WHERE user_id=?', (user_id,)
                )).fetchone()
                if row is None:
                    raise ValueError('Unknown Telegram user')
                await db.commit()
                return {'granted': granted, 'balance': int(row['balance'])}
            except BaseException:
                await db.rollback()
                raise

    async def record_channel_post_visit(
        self, event_key: str, user_id: int, post_code: str
    ) -> bool:
        """Count one opening, not MAX's paired bot_started and /start events."""
        now = int(time.time())
        async with self._lock:
            db = self._db()
            recent = await (await db.execute(
                """SELECT 1 FROM channel_post_visits
                   WHERE user_id=? AND post_code=? AND created_at>=?
                   LIMIT 1""",
                (user_id, post_code, now - 5),
            )).fetchone()
            if recent is not None:
                return False
            cursor = await db.execute(
                """INSERT INTO channel_post_visits(event_key,user_id,post_code,created_at)
                   VALUES (?,?,?,?) ON CONFLICT(event_key) DO NOTHING""",
                (event_key, user_id, post_code, now),
            )
            await db.commit()
            return cursor.rowcount == 1

    async def record_channel_post_generation(
        self, generation_id: str, post_code: str
    ) -> None:
        async with self._lock:
            await self._db().execute(
                """INSERT INTO channel_post_generations(generation_id,post_code)
                   VALUES (?,?) ON CONFLICT(generation_id) DO NOTHING""",
                (generation_id, post_code),
            )
            await self._db().commit()

    async def channel_post_stats(
        self, day_start: int, day_end: int
    ) -> dict[str, int]:
        db = self._db()
        visits = await (await db.execute(
            """SELECT COUNT(*) AS total, COUNT(DISTINCT user_id) AS unique_users,
                      SUM(CASE WHEN created_at>=? AND created_at<? THEN 1 ELSE 0 END) AS today
               FROM channel_post_visits""",
            (day_start, day_end),
        )).fetchone()
        post_generations = await (await db.execute(
            """SELECT COUNT(*) AS count FROM channel_post_generations cp
               JOIN generations g ON g.generation_id=cp.generation_id
               WHERE g.status='succeeded'
                 AND g.completed_at>=? AND g.completed_at<?""",
            (day_start, day_end),
        )).fetchone()
        acquired_generations = await (await db.execute(
            """SELECT COUNT(*) AS count FROM generations g
               JOIN users u ON u.user_id=g.user_id
               WHERE u.acquisition_source='channel_ideas'
                 AND g.status='succeeded'
                 AND g.completed_at>=? AND g.completed_at<?""",
            (day_start, day_end),
        )).fetchone()
        return {
            'visits_total': int(visits['total']),
            'visitors_unique': int(visits['unique_users']),
            'visits_today': int(visits['today'] or 0),
            'post_generations_today': int(post_generations['count']),
            'acquired_generations_today': int(acquired_generations['count']),
        }

    async def create_channel_post_draft(
        self, code: str, creator_id: int, description: str, image_file: str
    ) -> None:
        async with self._lock:
            await self._db().execute(
                """INSERT INTO channel_posts
                   (code,creator_id,description,image_file,status,created_at)
                   VALUES (?,?,?,?,'draft',?)""",
                (code, creator_id, description, image_file, int(time.time())),
            )
            await self._db().commit()

    async def get_channel_post(self, code: str) -> Any | None:
        return await (
            await self._db().execute(
                "SELECT * FROM channel_posts WHERE code=?", (code,)
            )
        ).fetchone()

    async def claim_channel_post_publish(self, code: str) -> bool:
        async with self._lock:
            cursor = await self._db().execute(
                """UPDATE channel_posts SET status='publishing'
                   WHERE code=? AND status='draft'""",
                (code,),
            )
            await self._db().commit()
            return cursor.rowcount == 1

    async def finish_channel_post_publish(
        self, code: str, channel_message_id: str | None, *,
        channel_url: str | None = None, uncertain: bool = False
    ) -> None:
        async with self._lock:
            await self._db().execute(
                """UPDATE channel_posts
                   SET status=?, channel_message_id=?, channel_url=?, published_at=?
                   WHERE code=? AND status='publishing'""",
                (
                    'uncertain' if uncertain else 'published',
                    channel_message_id,
                    channel_url,
                    None if uncertain else int(time.time()),
                    code,
                ),
            )
            await self._db().commit()

    async def update_channel_post_url(self, code: str, url: str) -> None:
        async with self._lock:
            await self._db().execute(
                "UPDATE channel_posts SET channel_url=? WHERE code=? AND status='published'",
                (url, code),
            )
            await self._db().commit()

    async def channel_post_report_rows(self) -> list[dict[str, Any]]:
        rows = await (await self._report_db().execute(
            """SELECT p.code, p.channel_message_id, p.channel_url, p.published_at,
                      (SELECT COUNT(*) FROM channel_post_visits v
                       WHERE v.post_code=p.code) AS visits,
                      (SELECT COUNT(*) FROM channel_post_generations c
                       JOIN generations g ON g.generation_id=c.generation_id
                       WHERE c.post_code=p.code AND g.status='succeeded')
                          AS generations
               FROM channel_posts p
               WHERE p.status='published'
               ORDER BY p.published_at DESC, p.code"""
        )).fetchall()
        return [dict(row) for row in rows]
