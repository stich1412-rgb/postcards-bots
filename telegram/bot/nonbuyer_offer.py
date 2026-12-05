"""One durable subscription offer after a new user's first unpaid hour."""
import asyncio
import logging
import time
from pathlib import Path

from .keyboards import keyboard
from .max_client import MaxAPIError
from .marketing import marketing_delivery, MarketingSuppressedError

log = logging.getLogger(__name__)
DELAY_SECONDS = 3600
IMAGE = Path(__file__).parent / 'assets/campaigns/nonbuyer-channel-gift-20261103.png'
TEXT = (
    '🎁 **+1 генераци за подписку — в подарок!**\n\n'
    'Подпишитесь на наш канал с шаблонами и получите **+1 генерацию**✨'
)


def buttons(url):
    return keyboard([
        [{'type': 'link', 'text': '✨ Подписаться на канал', 'url': url}],
        [{'type': 'callback', 'text': '🎁 Получить +1 генерацию', 'payload': 'tgideas:claim'}],
        [{'type': 'callback', 'text': 'Создать новое фото', 'payload': 'tgideas:create'}],
        [{'type': 'callback', 'text': 'Отказаться от рассылки', 'payload': 'marketing:unsubscribe'}],
    ])


SCHEMA = """
CREATE TABLE IF NOT EXISTS nonbuyer_channel_offers (
    user_id INTEGER PRIMARY KEY REFERENCES users(user_id),
    status TEXT NOT NULL CHECK(status IN ('sending','sent','skipped','unavailable','uncertain')),
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    message_id TEXT,
    error TEXT
);
"""


class NonbuyerOfferDatabaseMixin:
    async def nonbuyer_offer_eligible(self, user_id, start_at, now, channel_id):
        row = await (await self._db().execute(
            """SELECT 1 FROM users u WHERE u.user_id=? AND u.created_at>=?
               AND u.created_at<=? AND NOT EXISTS (
                   SELECT 1 FROM payments p WHERE p.user_id=u.user_id
                   AND (p.credited_at IS NOT NULL OR p.status='succeeded'))
               AND NOT EXISTS (SELECT 1 FROM channel_subscription_bonuses b
                   WHERE b.user_id=u.user_id AND b.channel_id=?)""",
            (user_id, start_at, now-DELAY_SECONDS, channel_id),
        )).fetchone()
        return row is not None

    async def claim_due_nonbuyer_offers(self, start_at, now, channel_id, limit=20):
        if start_at <= 0:
            return []
        async with self._lock:
            db = self._db()
            await db.execute('BEGIN IMMEDIATE')
            try:
                rows = await (await db.execute(
                    """SELECT u.user_id FROM users u WHERE u.created_at>=? AND u.created_at<=?
                       AND NOT EXISTS (SELECT 1 FROM nonbuyer_channel_offers o WHERE o.user_id=u.user_id)
                       AND NOT EXISTS (SELECT 1 FROM payments p WHERE p.user_id=u.user_id
                           AND (p.credited_at IS NOT NULL OR p.status='succeeded'))
                       AND NOT EXISTS (SELECT 1 FROM channel_subscription_bonuses b
                           WHERE b.user_id=u.user_id AND b.channel_id=?)
                       ORDER BY u.created_at,u.user_id LIMIT ?""",
                    (start_at, now-DELAY_SECONDS, channel_id, limit),
                )).fetchall()
                claimed = []
                for row in rows:
                    cursor = await db.execute(
                        """INSERT OR IGNORE INTO nonbuyer_channel_offers(user_id,status,created_at,updated_at)
                           VALUES (?,'sending',?,?)""", (row['user_id'],now,now),
                    )
                    if cursor.rowcount == 1:
                        claimed.append(row['user_id'])
                await db.commit()
                return claimed
            except BaseException:
                await db.rollback()
                raise

    async def finish_nonbuyer_offer(self, user_id, status, message_id=None, error=None):
        async with self._lock:
            await self._db().execute(
                """UPDATE nonbuyer_channel_offers SET status=?,updated_at=?,message_id=?,error=?
                   WHERE user_id=? AND status='sending'""",
                (status,int(time.time()),message_id,error,user_id),
            )
            await self._db().commit()


class NonbuyerChannelOffer:
    def __init__(self, settings, db, client):
        self.settings, self.db, self.client = settings, db, client

    async def send_due(self):
        start = self.settings.nonbuyer_channel_offer_start_at
        channel = self.settings.channel_post_chat_id
        url = self.settings.channel_post_url
        if start <= 0 or not channel or not url:
            return
        for uid in await self.db.claim_due_nonbuyer_offers(start,int(time.time()),channel):
            try:
                if (not await self.db.marketing_allowed(uid) or not await self.db.nonbuyer_offer_eligible(uid,start,int(time.time()),channel)):
                    await self.db.finish_nonbuyer_offer(uid,'skipped')
                    continue
                with marketing_delivery(self.db.marketing_allowed):
                    response = await self.client.send_image(uid,IMAGE.read_bytes(),TEXT,buttons(url))
                body = response.get('body') if isinstance(response,dict) else None
                mid = body.get('mid') if isinstance(body,dict) else None
                await self.db.finish_nonbuyer_offer(uid,'sent',message_id=mid)
            except MarketingSuppressedError:
                await self.db.finish_nonbuyer_offer(uid, 'skipped')
            except asyncio.CancelledError:
                # A durable 'sending' row prevents blind retries after a restart.
                raise
            except Exception as exc:
                status = 'unavailable' if isinstance(exc,MaxAPIError) and exc.status==403 else 'uncertain'
                await self.db.finish_nonbuyer_offer(uid,status,error=type(exc).__name__)
                log.warning('Nonbuyer channel offer delivery %s: user=%s error=%s',status,uid,type(exc).__name__)
            await asyncio.sleep(0.1)

    async def run(self):
        log.info('Nonbuyer channel offer enabled: start_at=%s delay_s=%s',
                 self.settings.nonbuyer_channel_offer_start_at,DELAY_SECONDS)
        while True:
            try:
                await self.send_due()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception('Nonbuyer channel offer check failed')
            await asyncio.sleep(60)
