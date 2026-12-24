from __future__ import annotations

from .media_download import configure_download_session, configure_limit_file, stats as media_download_stats
from .openai_image_fallback import OpenAIImageFallback

import asyncio
import hashlib
import json
import logging
import signal
import time
from collections import deque
from contextlib import suppress

import aiohttp
from aiohttp import web

from . import banka
from .config import Settings, load_settings
from .vk_ads import VKAds
from .content_safety import ContentSafetyClient
from .db import Database, PostgresDatabase
from .telegram_client import TelegramClient, normalize_update
from .openai_images import OpenAIImagesClient
from .reapi_video import ReAPIVideoClient
from .toasts import ToastWriter
from .plusvibe_video import PlusVibeVideoClient
from .timeweb_images import TimewebImages
from .reapi_images import ReAPIImagesClient, TemporaryImageStore
from .reapi_rate_limit import ReAPIRequestLimiter
from .image_jobs import ImageJobs
from .redaction import RedactingFormatter
from .service import BotService
from .webhook_guard import WebhookAdmissionGuard, guarded_kind
from .yandex_metrica import YandexMetricaClient
from .yookassa import PaymentService, YooKassaClient


log = logging.getLogger(__name__)


async def _handle_update(service: BotService, update: dict) -> None:
    if mapped := normalize_update(update):
        await service.handle_update(mapped)


async def _poll(service: BotService, client: TelegramClient, stop: asyncio.Event) -> None:
    marker: int | None = None
    backoff = 1
    while not stop.is_set():
        try:
            result = await client.get_updates(marker)
            marker = result.get("marker", marker)
            for update in result.get("updates", []):
                try:
                    await _handle_update(service, update)
                except Exception:
                    log.exception("Failed to handle Telegram update")
            backoff = 1
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Telegram polling error; retrying in %s seconds", backoff)
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=backoff)
            backoff = min(backoff * 2, 30)


async def _serve_http(
    service: BotService, client: TelegramClient, settings: Settings, stop: asyncio.Event
) -> None:
    webhook_outcomes: deque[tuple[float, bool, bool]] = deque()
    webhook_suppressed: deque[tuple[float, str]] = deque()
    flood_log_at: dict[int, float] = {}
    admission_guard = WebhookAdmissionGuard()
    await service.db.recover_webhook_inbox()
    # One token per accepted update wakes one idle worker at once. Workers used
    # to sleep a full second between inbox checks, which delayed every reply
    # by up to a second. The timeout below still polls for retries that
    # become due later.
    inbox_wakeup: asyncio.Queue[None] = asyncio.Queue(maxsize=64)

    async def webhook_worker() -> None:
        while not stop.is_set():
            try:
                item = await service.db.claim_webhook_update()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Webhook inbox claim failed; retrying")
                await asyncio.sleep(2)
                continue
            if item is None:
                try:
                    await asyncio.wait_for(inbox_wakeup.get(), timeout=1)
                except asyncio.TimeoutError:
                    pass
                continue
            event_key = str(item["event_key"])
            try:
                await service.handle_update(json.loads(item["payload"]), received_at_ms=int(item["received_at"]) // 1_000_000)
                status = await service.db.processed_update_status(event_key)
                if status == "done":
                    await service.db.finish_webhook_update(event_key)
                    admission_guard.release(event_key, completed=True)
                else:
                    # A restart may leave an old claim in processed_updates.
                    # Do not acknowledge this inbox entry until it can be retried.
                    await service.db.finish_webhook_update(
                        event_key, retry_delay=30, error="awaiting old processing claim",
                        count_failure=False,
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                delay = min(120, 2 ** min(int(item["attempts"]), 7))
                try:
                    quarantined = await service.db.finish_webhook_update(
                        event_key, retry_delay=delay, error=type(exc).__name__
                    )
                    if quarantined:
                        admission_guard.release(event_key, completed=True)
                        log.error("Webhook event quarantined after %s attempts: key=%s error=%s",
                                  item['attempts'], event_key, type(exc).__name__)
                    else:
                        log.warning("Webhook inbox event failed (%s); retrying in %ss",
                                    type(exc).__name__, delay)
                except Exception:
                    log.exception("Webhook inbox retry update failed")
                    await asyncio.sleep(2)

    workers = [asyncio.create_task(webhook_worker(), name=f"webhook-worker-{i}")
               for i in range(32)] if settings.mode == "webhook" else []

    def record_webhook(success: bool, database_locked: bool = False) -> None:
        now = time.monotonic()
        webhook_outcomes.append((now, success, database_locked))
        while webhook_outcomes and now - webhook_outcomes[0][0] > 60:
            webhook_outcomes.popleft()

    def record_suppression(reason: str, user_id: int) -> None:
        now = time.monotonic()
        webhook_suppressed.append((now, reason))
        while webhook_suppressed and now - webhook_suppressed[0][0] > 60:
            webhook_suppressed.popleft()
        if reason == "flood" and now - flood_log_at.get(user_id, -100.0) >= 60:
            log.warning("Webhook menu callback flood suppressed for user %s", user_id)
            flood_log_at[user_id] = now
            if len(flood_log_at) > 5000:
                flood_log_at.clear()

    async def health(_: web.Request) -> web.Response:
        now = time.monotonic()
        recent = [
            entry for entry in webhook_outcomes
            if now - entry[0] <= 60
        ]
        inbox = await service.db.webhook_inbox_stats()
        return web.json_response({
            "status": "ok",

            "image_primary": ({"provider": "timeweb", "model": TimewebImages.MODEL,
                               "quality": "low", "reserve": ["reapi"],
                               "size": "1008x1008"}
                              if getattr(service.images, "timeweb", None) else
                              {"provider": "reapi", "model": service.images.model,
                               "quality": service.images.quality, "reserve": []}
                              if getattr(service.images, "reapi_only", False) else None),
            "release": "tg-max-sync-20261120",
            "image_model": service.images.model,
            "image_quality": service.images.quality,
            "video_model": service.video.model if service.video is not None else None,
            "video_workers": service._video_generation_concurrency,
            "image_workers": service._generation_concurrency,
            "animation_gift": True,
            "media_download": media_download_stats(),
            "webhook_requests_60s": len(recent),
            "webhook_errors_60s": sum(not entry[1] for entry in recent),
            "database_locks_60s": sum(entry[2] for entry in recent),
            "webhook_suppressed_60s": sum(
                now - at <= 60 for at, _ in webhook_suppressed
            ),
            "webhook_flood_suppressed_60s": sum(
                now - at <= 60 and reason == "flood"
                for at, reason in webhook_suppressed
            ),
            "image_queue": service._generation_queue.qsize(),
            "image_active": service._active_generations,
            "video_queue": service._video_generation_queue.qsize(),
            "video_active": service._active_video_generations,
            "webhook_inbox": inbox,
            "webhook_dead_letters": await service.db.webhook_dead_letter_stats(),
        })

    async def webhook_handler(request: web.Request) -> web.Response:
        if request.headers.get("X-Telegram-Bot-Api-Secret-Token") != settings.webhook_secret:
            raise web.HTTPUnauthorized()
        event_key: str | None = None
        reserved = False
        try:
            raw_update = await request.json()
            if not isinstance(raw_update, dict):
                raise ValueError("Invalid Telegram update")
            update = normalize_update(raw_update)
            if update is None:
                return web.json_response({"ok": True})
            event_key = hashlib.sha256(json.dumps(
                update, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode()).hexdigest()
            callback_user = (update.get("callback") or {}).get("user") or {}
            message_sender = (update.get("message") or {}).get("sender") or {}
            user = update.get("user") or {}
            user_id = int(callback_user.get("user_id") or
                          message_sender.get("user_id") or
                          user.get("user_id") or update.get("chat_id") or 0)
            admission = admission_guard.admit(update, user_id, event_key)
            if admission in {"duplicate", "flood"}:
                record_suppression(admission, user_id)
                record_webhook(True)
                return web.json_response({"ok": True})
            reserved = admission == "admitted"
            inserted = await service.db.enqueue_webhook_update(
                event_key, user_id, update,
                max_pending_for_user=20 if guarded_kind(update) else None,
            )
            if inserted:
                try:
                    inbox_wakeup.put_nowait(None)
                except asyncio.QueueFull:
                    pass  # Enough wake-ups are queued; workers drain the inbox anyway.
            else:
                admission_guard.release(event_key, completed=False)
        except (ValueError, TypeError):
            if reserved and event_key is not None:
                admission_guard.release(event_key, completed=False)
            record_webhook(False)
            raise web.HTTPBadRequest() from None
        except Exception as exc:
            if reserved and event_key is not None:
                admission_guard.release(event_key, completed=False)
            record_webhook(False, 'database is locked' in str(exc).lower())
            log.exception("Webhook inbox commit failed")
            raise web.HTTPServiceUnavailable() from None
        record_webhook(True)
        return web.json_response({"ok": True})

    async def banka_webhook(request: web.Request) -> web.Response:
        if service.payments is None:
            raise web.HTTPServiceUnavailable()
        try:
            event = banka.verify_event(await request.read(), request.headers.get('X-Webhook-Signature', ''))
            await service.payments.handle_banka_event(*event)
        except (ValueError, TypeError):
            raise web.HTTPBadRequest() from None
        except Exception:
            log.warning('BANKA webhook unavailable, awaiting provider retry')
            raise web.HTTPServiceUnavailable() from None
        return web.json_response({'ok': True})

    async def payment_webhook(request: web.Request) -> web.Response:
        if service.payments is None:
            raise web.HTTPServiceUnavailable()
        try:
            payload = await request.json()
            if not isinstance(payload, dict):
                raise ValueError('Invalid payload')
            await service.payments.handle_webhook(payload)
        except (ValueError, TypeError, AttributeError):
            raise web.HTTPBadRequest() from None
        except Exception:
            log.warning('YooKassa webhook failed; waiting for provider retry')
            raise web.HTTPServiceUnavailable() from None
        return web.json_response({'ok': True})

    app = web.Application(client_max_size=2 * 1024 * 1024)
    app.router.add_get("/health", health)
    image_store = getattr(getattr(service, 'images', None), 'store', None)
    if image_store is not None:
        app.router.add_get(TemporaryImageStore.PATH + '{token}', image_store.handle)
    if settings.mode == "webhook":
        app.router.add_post(settings.webhook_path, webhook_handler)
    app.router.add_post('/yookassa/webhook', payment_webhook)
    app.router.add_post('/banka/webhook', banka_webhook)
    service.vk_ads.add_routes(app)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", settings.port)
    await site.start()
    log.info("Webhook server is listening on port %s", settings.port)
    try:
        if settings.mode == "webhook":
            await client.ensure_webhook(
                settings.webhook_public_url, settings.webhook_secret,
                ip_address=getattr(settings, 'telegram_webhook_ip_address', None),
            )
        await stop.wait()
    finally:
        await runner.cleanup()
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)


def build_ai_clients(settings: Settings, session: aiohttp.ClientSession):
    """Use OpenAI for analysis and safety, ReAPI for image and video generation."""
    limiter = ReAPIRequestLimiter()
    image_store = TemporaryImageStore(
        settings.reapi_media_public_url, ttl=7200,
        directory=settings.database_path.parent / 'reapi-input',
    )
    analysis_client = OpenAIImagesClient(
        settings.openai_api_key,
        session,
        settings.image_model,
        settings.analysis_model,
        settings.image_quality,
        settings.image_size,
        max_retries=settings.openai_max_retries,
        retry_base_seconds=settings.openai_retry_base_seconds,
        retry_max_seconds=settings.openai_retry_max_seconds,
    )
    image_client = ReAPIImagesClient(
        settings.reapi_api_key, session, analysis_client, image_store,
        model=settings.reapi_image_model, quality=settings.image_quality,
        size=settings.image_size, limiter=limiter,
        jobs=ImageJobs(settings.database_path.parent / 'image-jobs'),
    )
    content_safety = ContentSafetyClient(
        settings.openai_api_key,
        session,
        vision_model=settings.content_safety_model,
        fallback_vision_model=settings.content_safety_fallback_model,
        image_detail=settings.content_safety_image_detail,
        max_retries=min(3, settings.openai_max_retries),
        review_same_model=True,
    )
    video_client = (
        ReAPIVideoClient(
            settings.reapi_api_key,
            session,
            model=settings.reapi_video_model,
            resolution=settings.reapi_video_resolution,
            aspect_ratio=settings.reapi_video_aspect_ratio,
            max_retries=settings.openai_max_retries,
            limiter=limiter,
        )
        if settings.reapi_api_key else None
    )
    video_client = PlusVibeVideoClient.configured(
        session, video_client,
        resolution=settings.reapi_video_resolution,
        aspect_ratio=settings.reapi_video_aspect_ratio,
        max_retries=settings.openai_max_retries,
    )
    return image_client, content_safety, video_client


async def async_main() -> None:
    settings = load_settings()
    configure_limit_file(settings.database_path.parent / "media-download-limit")
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    for handler in logging.getLogger().handlers:
        handler.setFormatter(RedactingFormatter(
            "%(asctime)s %(levelname)s %(name)s: %(message)s"
        ))
    if settings.subscription_required and settings.missing_channel_ids:
        log.warning("Missing channel IDs: %s", ", ".join(settings.missing_channel_ids))
    if not settings.admin_ids:
        log.warning("ADMIN_IDS is empty; /stats will be unavailable")

    db = (PostgresDatabase(settings.database_path, settings.database_url)
          if settings.database_url else Database(settings.database_path))
    preserved = ImageJobs(settings.database_path.parent / 'image-jobs').preserve_ids()
    await db.connect(preserve_generation_ids=preserved)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)

    timeout = aiohttp.ClientTimeout(total=60)
    async with (aiohttp.ClientSession(timeout=timeout) as session,
                aiohttp.ClientSession(timeout=timeout, connector=aiohttp.TCPConnector(limit=100, limit_per_host=100, keepalive_timeout=75), cookie_jar=aiohttp.DummyCookieJar()) as telegram_session,
                aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=100, limit_per_host=100, force_close=True), cookie_jar=aiohttp.DummyCookieJar()) as media_session):
        configure_download_session(media_session)
        max_client = TelegramClient(settings.telegram_bot_token, telegram_session)
        image_client, content_safety, video_client = build_ai_clients(settings, session)
        image_client.fallback = OpenAIImageFallback(db, settings.openai_api_key, session, image_client._normalize_output)
        await image_client.fallback.initialize()
        import os
        image_client.reapi_only = os.getenv("TG_REAPI_IMAGES_ONLY") == "1"
        if not image_client.reapi_only:
            image_client.timeweb = TimewebImages.configured(session)
            if image_client.timeweb is None:
                image_client.reapi_only = True
        metrica_client = (
            YandexMetricaClient(
                settings.metrica_counter_id,
                settings.metrica_measurement_secret,
                session,
                settings.metrica_site_url,
            )
            if settings.metrica_counter_id and settings.metrica_measurement_secret
            else None
        )
        payments = None
        if settings.yookassa_enabled:
            payments = PaymentService(
                YooKassaClient(settings.yookassa_shop_id, settings.yookassa_secret_key,
                               session, settings.yookassa_return_url),
                db, max_client, settings.admin_ids, metrica_client,
            )
            try:
                await payments.start()
                log.info('YooKassa payments enabled; shop=%s', settings.yookassa_shop_id)
            except Exception:
                log.exception('YooKassa is unavailable; bot continues with manager purchase fallback')
                await payments.stop()
                await payments._alert_admin('⚠️ Не удалось включить оплату ЮKassa. Проверьте серверные логи и настройки магазина.')
                payments = None
        service = BotService(
            settings,
            db,
            max_client,
            image_client,
            metrica_client,
            payments,
            video_client,
            content_safety,
        )
        service.vk_ads = VKAds(db, session)
        service.toasts = ToastWriter.configured(session)
        await service.vk_ads.start()
        await service.start()
        try:
            me = await max_client.me()
            log.info("Started Telegram bot @%s (%s)", me.get("username"), me.get("user_id"))
            http_task = asyncio.create_task(_serve_http(service, max_client, settings, stop))
            if settings.mode == "polling":
                await max_client.delete_webhook()
                await _poll(service, max_client, stop)
            else:
                await http_task
        finally:
            stop.set()
            if 'http_task' in locals():
                await asyncio.gather(http_task, return_exceptions=True)
            await service.vk_ads.stop()
            await service.stop()
            await db.close()


def run() -> None:
    asyncio.run(async_main())


if __name__ == "__main__":
    run()
