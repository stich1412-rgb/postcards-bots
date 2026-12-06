"""Complimentary animation entitlements, independent of every spendable balance."""
import os
import time
import uuid

# The complimentary animation is retired. Gifts that were already reserved are
# still completed; no new gift is offered or reserved unless this is set to 1.
ANIMATION_GIFT_ENABLED = os.getenv('ANIMATION_GIFT_ENABLED', '0') == '1'

SCHEMA = """
CREATE TABLE IF NOT EXISTS animation_gifts (
    user_id INTEGER PRIMARY KEY REFERENCES users(user_id),
    video_id TEXT NOT NULL UNIQUE REFERENCES video_generations(video_id),
    image_submission_started_at INTEGER,
    image_task_id TEXT,
    next_attempt_at INTEGER NOT NULL DEFAULT 0,
    retry_count INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    completed_at INTEGER
);
CREATE TABLE IF NOT EXISTS animation_gift_attempts (
    video_id TEXT PRIMARY KEY REFERENCES video_generations(video_id),
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    image_credits INTEGER,
    portrait_ready_at INTEGER,
    private_assets_cleaned_at INTEGER,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS animation_gift_grants (
    grant_id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL,
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    created_at INTEGER NOT NULL,
    UNIQUE(campaign_id,user_id)
);
CREATE TABLE IF NOT EXISTS animation_gift_grant_attempts (
    video_id TEXT PRIMARY KEY REFERENCES animation_gift_attempts(video_id),
    grant_id TEXT NOT NULL REFERENCES animation_gift_grants(grant_id)
);
CREATE INDEX IF NOT EXISTS animation_gift_grants_user ON animation_gift_grants(user_id);
CREATE INDEX IF NOT EXISTS animation_gift_claims_grant ON animation_gift_grant_attempts(grant_id);
CREATE INDEX IF NOT EXISTS idx_animation_gift_attempts_uncleaned ON animation_gift_attempts(created_at) WHERE private_assets_cleaned_at IS NULL;
CREATE TABLE IF NOT EXISTS animation_gift_history (
    video_id TEXT PRIMARY KEY REFERENCES video_generations(video_id),
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    image_submission_started_at INTEGER,
    image_task_id TEXT,
    next_attempt_at INTEGER NOT NULL,
    retry_count INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    completed_at INTEGER,
    archived_at INTEGER NOT NULL
);
"""


class AnimationGiftDatabaseMixin:
    async def _animation_gift_choice(self, db, user_id):
        # The current round must settle before any other entitlement can start.
        row = await (await db.execute("""SELECT g.completed_at,v.status,
            EXISTS(SELECT 1 FROM generation_delivery_uncertain u
                   WHERE u.kind='video' AND u.generation_id=g.video_id) AS uncertain,
            EXISTS(SELECT 1 FROM animation_gift_grant_attempts x
                   WHERE x.video_id=g.video_id) AS additional
            FROM animation_gifts g JOIN video_generations v ON v.video_id=g.video_id
            WHERE g.user_id=?""", (user_id,))).fetchone()
        if row is None:
            return 'original'
        if row['uncertain'] or row['status'] not in {'failed','succeeded'}:
            return None
        if row['completed_at'] is None and row['status']=='failed' and not row['additional']:
            return 'original'
        # Failed attempts retain their right; success/active/ambiguous claims block it.
        grant = await (await db.execute("""SELECT g.grant_id FROM animation_gift_grants g
            WHERE g.user_id=? AND NOT EXISTS (
                SELECT 1 FROM animation_gift_grant_attempts a
                JOIN video_generations v ON v.video_id=a.video_id
                WHERE a.grant_id=g.grant_id AND (v.status<>'failed' OR EXISTS (
                    SELECT 1 FROM generation_delivery_uncertain u
                    WHERE u.kind='video' AND u.generation_id=v.video_id)))
            ORDER BY g.created_at,g.grant_id LIMIT 1""", (user_id,))).fetchone()
        return grant['grant_id'] if grant else None

    async def animation_gift_available(self, user_id):
        if not ANIMATION_GIFT_ENABLED:
            return False
        async with self._lock:
            return await self._animation_gift_choice(self._db(),user_id) is not None

    async def animation_gift_is_additional(self, user_id):
        if not ANIMATION_GIFT_ENABLED:
            return False
        async with self._lock:
            choice=await self._animation_gift_choice(self._db(),user_id)
            return choice is not None and choice!='original'

    async def animation_gift(self, video_id):
        async with self._lock:
            row = await (await self._db().execute(
                'SELECT * FROM animation_gifts WHERE video_id=?', (video_id,))).fetchone()
        return dict(row) if row is not None else None

    async def reserve_animation_gift(self, user_id, photo_url):
        """The nominal free unit is sponsored; never debit or grant spendable balance."""
        if not ANIMATION_GIFT_ENABLED:
            return None
        video_id=uuid.uuid4().hex;now=int(time.time())
        async with self._lock:
            db=self._db()
            try:
                await db.execute('BEGIN IMMEDIATE')
                # Serialize same-user reservations across PostgreSQL connections.
                await db.execute('UPDATE users SET updated_at=updated_at WHERE user_id=?',(user_id,))
                choice=await self._animation_gift_choice(db,user_id)
                if choice is None:
                    await db.rollback();return None
                row=await (await db.execute('SELECT state,selected_theme,custom_description FROM users WHERE user_id=?',(user_id,))).fetchone()
                if row is None or row['state'] not in {'awaiting_video_photo','awaiting_video_description'} or row['selected_theme']!='animate_photo':
                    await db.rollback();return None
                await db.execute("""INSERT INTO video_generations
                    (video_id,user_id,duration,resolution,audio,cost,used_free_bonus,used_manual_bonus,photo_url,prompt,status,created_at)
                    VALUES(?,?,10,'720p',0,1,1,0,?,'','queued',?)""",(video_id,user_id,photo_url,now))
                # Keep the complete prior round, including its provider ID and receipt history.
                await db.execute("""INSERT OR IGNORE INTO animation_gift_history
                    (video_id,user_id,image_submission_started_at,image_task_id,next_attempt_at,
                     retry_count,created_at,completed_at,archived_at)
                    SELECT video_id,user_id,image_submission_started_at,image_task_id,next_attempt_at,
                     retry_count,created_at,completed_at,? FROM animation_gifts WHERE user_id=?""",(now,user_id))
                await db.execute("""INSERT INTO animation_gifts(user_id,video_id,created_at)
                    VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET
                    video_id=excluded.video_id,created_at=excluded.created_at,completed_at=NULL,
                    image_submission_started_at=NULL,image_task_id=NULL,next_attempt_at=0,retry_count=0
                    """,(user_id,video_id,now))
                await db.execute('INSERT INTO animation_gift_attempts(video_id,user_id,created_at) VALUES(?,?,?)',(video_id,user_id,now))
                if choice!='original':
                    await db.execute('INSERT INTO animation_gift_grant_attempts(video_id,grant_id) VALUES(?,?)',(video_id,choice))
                changed=await db.execute("""UPDATE users SET state=NULL,selected_theme=NULL,
                    custom_description=NULL,pending_photo_url=NULL,pending_photo_created_at=NULL,updated_at=?
                    WHERE user_id=? AND state IN ('awaiting_video_photo','awaiting_video_description') AND selected_theme='animate_photo'""",(now,user_id))
                if changed.rowcount!=1:
                    await db.rollback();return None
                await db.commit();return video_id
            except BaseException:
                await db.rollback();raise

    async def claim_animation_gift_image(self, video_id):
        async with self._lock:
            db=self._db()
            try:
                cur=await db.execute("""UPDATE animation_gifts SET image_submission_started_at=?
                    WHERE video_id=? AND image_submission_started_at IS NULL AND image_task_id IS NULL
                      AND completed_at IS NULL""",(int(time.time()),video_id))
                await db.commit();return cur.rowcount==1
            except BaseException:
                await db.rollback();raise

    async def save_animation_gift_image_task(self, video_id, task_id):
        async with self._lock:
            db=self._db()
            try:
                cur=await db.execute("""UPDATE animation_gifts SET image_task_id=?
                    WHERE video_id=? AND (image_task_id IS NULL OR image_task_id=?)""",(task_id,video_id,task_id))
                await db.commit()
                if cur.rowcount!=1:raise RuntimeError('Gift image owner changed')
            except BaseException:
                await db.rollback();raise

    async def defer_animation_gift(self, video_id):
        async with self._lock:
            db=self._db()
            try:
                await db.execute('UPDATE animation_gifts SET next_attempt_at=?,retry_count=retry_count+1 WHERE video_id=?',
                                 (int(time.time())+30,video_id))
                await db.commit()
            except BaseException:
                await db.rollback();raise

    async def record_animation_gift_portrait(self, video_id, credits):
        value=int(credits) if isinstance(credits,(int,float)) and not isinstance(credits,bool) and credits>=0 else None
        async with self._lock:
            db=self._db()
            try:
                await db.execute('UPDATE animation_gift_attempts SET image_credits=COALESCE(image_credits,?),portrait_ready_at=COALESCE(portrait_ready_at,?) WHERE video_id=?',
                                 (value,int(time.time()),video_id))
                await db.commit()
            except BaseException:
                await db.rollback();raise

    async def animation_gifts_to_cleanup(self):
        async with self._lock:
            rows=await (await self._db().execute("""SELECT a.video_id FROM animation_gift_attempts a
                JOIN video_generations v ON v.video_id=a.video_id
                WHERE a.private_assets_cleaned_at IS NULL AND v.status IN ('succeeded','failed')
                ORDER BY a.created_at LIMIT 50""")).fetchall()
        return [str(row['video_id']) for row in rows]

    async def mark_animation_gift_cleaned(self, video_id):
        async with self._lock:
            db=self._db()
            try:
                await db.execute('UPDATE animation_gift_attempts SET private_assets_cleaned_at=? WHERE video_id=?',
                                 (int(time.time()),video_id))
                await db.commit()
            except BaseException:
                await db.rollback();raise

    async def animation_gift_video_started_at(self,video_id):
        async with self._lock:
            row=await (await self._db().execute(
                'SELECT submission_started_at FROM video_generations WHERE video_id=?',
                (video_id,))).fetchone()
        return row[0] if row else None
