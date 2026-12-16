"""Durable decisions for image output checks and idempotent rejection notices."""
import json
import time

OUTPUT_IMAGE_POLICY_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS image_output_reviews (
    generation_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', categories TEXT NOT NULL DEFAULT '[]',
    notice_status TEXT NOT NULL DEFAULT 'pending', updated_at INTEGER NOT NULL,
    policy_version INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS image_output_reviews_status ON image_output_reviews(status,updated_at);
"""


class ImageReviewDatabaseMixin:
    async def image_review(self, generation_id):
        async with self._gen_lock:
            return await (await self._gen_db().execute('SELECT * FROM image_output_reviews WHERE generation_id=?', (generation_id,))).fetchone()

    async def set_image_review(self, generation_id, user_id, status, categories=(), *, policy_version=0):
        if status not in {'approved','rejected'}:
            raise ValueError('Invalid image review verdict')
        async with self._gen_lock:
            db = self._gen_db()
            try:
                # A saved rejection can never be overwritten by another review.
                await db.execute('''INSERT INTO image_output_reviews
                    (generation_id,user_id,status,categories,updated_at,policy_version) VALUES (?,?,?,?,?,?)
                    ON CONFLICT(generation_id) DO UPDATE SET status=excluded.status,
                    categories=excluded.categories,updated_at=excluded.updated_at,policy_version=excluded.policy_version
                    WHERE image_output_reviews.status='pending' OR
                          (image_output_reviews.status='approved' AND
                           image_output_reviews.policy_version < excluded.policy_version) ''',
                    (generation_id,user_id,status,json.dumps(list(categories)),int(time.time()),policy_version))
                await db.commit()
            except BaseException:
                await db.rollback()
                raise

    async def rejected_image_reviews(self):
        async with self._gen_lock:
            return await (await self._gen_db().execute("""SELECT * FROM image_output_reviews
                WHERE status='rejected' AND notice_status='pending'
                ORDER BY updated_at LIMIT 20""")).fetchall()

    async def claim_image_rejection_notice(self, generation_id):
        async with self._gen_lock:
            db = self._gen_db()
            try:
                cursor = await db.execute("""UPDATE image_output_reviews SET notice_status='attempted'
                    WHERE generation_id=? AND notice_status='pending' AND status='rejected'""", (generation_id,))
                await db.commit()
                return cursor.rowcount == 1
            except BaseException:
                await db.rollback()
                raise
