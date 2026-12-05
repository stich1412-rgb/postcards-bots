"""Background one-hour offer, guarded again immediately before MAX delivery."""
import asyncio
import hashlib
import logging
from pathlib import Path
import time

from .max_client import MaxAPIError, MaxDeliveryUncertainError, marketing_delivery, message_id_from_response
from .music_channel_bonus import (
    MUSICAL_CARDS_BONUS_CALLBACK, MUSICAL_CARDS_CHANNEL_NAME,
    MUSICAL_CARDS_CHANNEL_URL, music_bonus_buttons,
)
from .hour_subscription_db import MAX_ATTEMPTS
from .queue_wakeup import wait_for_queue_change

log=logging.getLogger(__name__)
IMAGE_PATH=Path(__file__).resolve().parent.parent/'data/subscription-bonus-20261031-horizontal-v2.png'
IMAGE_SHA256='ca115d0b6f2a5eed363d3f0d48bbfc93dced93f4e78edb6a5bcd7f87d6eb3f0f'
MESSAGE=(
    '🎁 **Ловите подарок — +1 генерация!**\n\n'
    f'Подпишитесь на канал [{MUSICAL_CARDS_CHANNEL_NAME}]({MUSICAL_CARDS_CHANNEL_URL}) '
    'по кнопке ниже и получите **ещё одну генерацию** '
    'для создания новой открытки или фото ✨'
)


class HourSubscriptionOffer:
    def __init__(self, db, client, *, image_path=IMAGE_PATH):
        self.db=db
        self.client=client
        self.image_path=image_path
        self._image_token=None

    async def _token(self):
        if self._image_token is None:
            key='hour_subscription_offer:'+IMAGE_SHA256
            self._image_token=await self.db.cached_asset_token(key)
            if self._image_token is None:
                data=await asyncio.to_thread(self.image_path.read_bytes)
                if hashlib.sha256(data).hexdigest()!=IMAGE_SHA256:
                    raise ValueError('Hour offer image differs from administrator preview')
                self._image_token=await self.client.upload_image(data,filename=self.image_path.name)
                await self.db.cache_asset_token(key,self._image_token)
        return self._image_token

    async def _delivery_allowed(self,user_id):
        # Includes the mandatory consent check and rechecks payment/reward after
        # shared scheduler waits and before each HTTP send/retry.
        return (await self.db.marketing_allowed(user_id)
                and await self.db.hour_subscription_offer_eligible(user_id,int(time.time())))

    async def send_due(self):
        for _ in range(25):
            row=await self.db.claim_hour_subscription_offer(int(time.time()))
            if row is None:return
            user_id=row['user_id'];sending=False
            try:
                if not await self._delivery_allowed(user_id):
                    await self.db.finish_hour_subscription_offer(user_id,'skipped')
                    continue
                token=await self._token()
                with marketing_delivery(self._delivery_allowed):
                    sending=True
                    result=await asyncio.wait_for(self.client.send_image_token(
                        user_id,token,MESSAGE,music_bonus_buttons(MUSICAL_CARDS_BONUS_CALLBACK),
                    ),timeout=45)
                mid=message_id_from_response(result)
                if not mid:raise MaxDeliveryUncertainError()
                await self.db.finish_hour_subscription_offer(user_id,'sent',message_id=mid)
            except asyncio.CancelledError:
                # Durable sending claims become uncertain on startup, never resent.
                raise
            except MaxDeliveryUncertainError:
                await self.db.finish_hour_subscription_offer(user_id,'uncertain',error='delivery.uncertain')
            except MaxAPIError as exc:
                if exc.code=='marketing.opted_out':
                    status='skipped'
                elif exc.status in (403,404):
                    status='unavailable'
                elif (exc.status==429 or exc.code=='attachment.not.ready') and row['attempts']<MAX_ATTEMPTS:
                    status='pending'
                else:
                    status='failed'
                if exc.code=='attachment.not.ready':self._image_token=None
                await self.db.finish_hour_subscription_offer(
                    user_id,status,error=f'max.{exc.status}.{exc.code}',retry_at=int(time.time())+600,
                )
            except Exception as exc:
                status='uncertain' if sending else ('pending' if row['attempts']<MAX_ATTEMPTS else 'failed')
                await self.db.finish_hour_subscription_offer(
                    user_id,status,error=type(exc).__name__,retry_at=int(time.time())+600,
                )
                log.warning('Hour subscription offer deferred: %s',type(exc).__name__)

    async def run(self):
        started_at = int(time.time())
        initialized = False
        wakeup = self.db.hour_subscription_offer_wakeup
        while True:
            wakeup.clear()
            try:
                if not initialized:
                    await self.db.initialize_hour_subscription_offer(started_at)
                    initialized = True
                due_at = await self.db.next_hour_subscription_offer_at()
                if due_at is not None and due_at <= time.time():
                    await self.send_due()
                    due_at = await self.db.next_hour_subscription_offer_at()
                    if due_at is not None and due_at <= time.time():
                        # Keep the existing delay between consecutive full batches.
                        await asyncio.sleep(30)
                        continue
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception('Hour subscription offer cycle failed')
                await asyncio.sleep(30)
                continue
            await wait_for_queue_change(wakeup, due_at, fallback=60)
