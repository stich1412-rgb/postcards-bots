from __future__ import annotations

from .service import VIDEO_GENERATION_COST, VIDEO_RESOLUTION
from .animation_gift_db import ANIMATION_GIFT_ENABLED
from .media_download import configure_download_session, configure_limit_file, stats as media_download_stats

import asyncio
import hashlib
import json
import os
import logging
import signal
import time
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any

import aiohttp
from aiohttp import web

from .max_webhook_ingress import registration_url
from .config import Settings, load_settings
from .vk_ads import VKAds
from .content_safety import ContentSafetyClient
from .luna_route import response_provider
from .db import Database, PostgresDatabase
from .max_client import MaxClient
from .openai_images import OpenAIImagesClient
from .timeweb_images import TimewebImages
from .reapi_images import ReAPIImagesClient, TemporaryImageStore
from .reapi_video import ReAPIVideoClient
from .toasts import ToastWriter
from .plusvibe_video import PlusVibeVideoClient
from .reapi_rate_limit import ReAPIRequestLimiter
from .reapi_text import ReAPIResponsesClient
from .service import BotService
from .webhook_guard import WebhookAdmissionGuard, guarded_kind
from .webhook_runtime import InboxWakeup, WebhookTimings
from . import update_stats
from . import banka
from .webhook_backlog import webhook_backlog_context, should_check_supersession, navigation_reply_stats
from .photo_input import photo_input_stats
from .yandex_metrica import YandexMetricaClient
from .yookassa import PaymentService, YooKassaClient


log = logging.getLogger(__name__)


async def _poll(service: BotService, client: MaxClient, stop: asyncio.Event) -> None:
    marker: int | None = None
    backoff = 1
    while not stop.is_set():
        try:
            result = await client.get_updates(marker)
            marker = result.get("marker", marker)
            for update in result.get("updates", []):
                try:
                    await service.handle_update(update)
                except Exception:
                    log.exception("Failed to handle MAX update")
            backoff = 1
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("MAX polling error; retrying in %s seconds", backoff)
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=backoff)
            backoff = min(backoff * 2, 30)


async def _retry_webhook_storage(
    operation: Callable[[], Awaitable[Any]], *, event_key: str, stage: str,
) -> Any:
    """Keep responsibility for a claimed event until its state is persisted.

    A storage failure must not send the worker on to a different event while
    leaving this one permanently processing. The operation itself must be
    idempotent; in particular, this never repeats a user's action.
    """
    delay = .25
    last_warning = float('-inf')
    while True:
        try:
            return await operation()
        except asyncio.CancelledError:
            # Startup recovery can reclaim the persisted processing row.
            raise
        except Exception as exc:
            now = asyncio.get_running_loop().time()
            if now - last_warning >= 30:
                log.warning(
                    "Webhook storage unavailable; retaining event: key=%s stage=%s error=%s",
                    event_key, stage, type(exc).__name__,
                )
                last_warning = now
            await asyncio.sleep(delay)
            delay = min(5, delay * 2)


async def _process_webhook_item(
    service: BotService, admission_guard: WebhookAdmissionGuard,
    item: dict[str, Any],
) -> None:
    event_key = str(item["event_key"])
    handling_error: str | None = None
    try:
        update = json.loads(item["payload"])
        superseded = (should_check_supersession(update, item["received_at"])
                      and await service.db.webhook_has_later_update(event_key))
        with webhook_backlog_context(item["received_at"], superseded=superseded):
            await service.handle_update(update, event_key=event_key)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        handling_error = type(exc).__name__

    if handling_error is not None:
        delay = min(120, 2 ** min(int(item["attempts"]), 7))
        quarantined = await _retry_webhook_storage(
            lambda: service.db.finish_webhook_update(
                event_key, retry_delay=delay, error=handling_error,
            ),
            event_key=event_key, stage="record_failure",
        )
        if quarantined:
            admission_guard.release(event_key, completed=True)
            log.error("Webhook event quarantined after %s attempts: key=%s error=%s",
                      item['attempts'], event_key, handling_error)
        else:
            log.warning("Webhook inbox event failed (%s); retrying in %ss",
                        handling_error, delay)
        return

    status = await _retry_webhook_storage(
        lambda: service.db.processed_update_status(event_key),
        event_key=event_key, stage="read_completion",
    )
    if status == "done":
        await _retry_webhook_storage(
            lambda: service.db.finish_webhook_update(event_key),
            event_key=event_key, stage="acknowledge",
        )
        admission_guard.release(event_key, completed=True)
    else:
        # A previous process may have left a fresh processing claim. Waiting
        # for that claim to expire is not another failed handling attempt.
        await _retry_webhook_storage(
            lambda: service.db.finish_webhook_update(
                event_key, retry_delay=30, error="awaiting old processing claim",
                count_failure=False,
            ),
            event_key=event_key, stage="await_previous_claim",
        )


async def _webhook_worker(service, admission_guard, stop, wakeup, timings):
    while not stop.is_set():
        revision = wakeup.revision
        try:
            item = await service.db.claim_webhook_update()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Webhook inbox claim failed; retrying")
            await asyncio.sleep(2)
            continue
        if item is None:
            await wakeup.wait(revision)
            continue
        # One successful claim can release more queued work for other users.
        wakeup.notify()
        try:
            with timings.observe(item), update_stats.observe(item):
                await _process_webhook_item(service, admission_guard, item)
        finally:
            # Completing the earlier event makes the same user's next event
            # eligible. Wake a waiter even if no new HTTP request arrived.
            wakeup.notify()


async def _run_webhook(
    service: BotService, client: MaxClient, settings: Settings, stop: asyncio.Event,
    image_store: TemporaryImageStore | None = None,
) -> None:
    assert settings.webhook_public_url and settings.webhook_secret
    webhook_outcomes: deque[tuple[float, bool, bool]] = deque()
    webhook_suppressed: deque[tuple[float, str]] = deque()
    flood_log_at: dict[int, float] = {}
    admission_guard = WebhookAdmissionGuard()
    await service.db.recover_webhook_inbox()

    wakeup = InboxWakeup()
    timings = WebhookTimings()
    workers = [
        asyncio.create_task(
            _webhook_worker(service, admission_guard, stop, wakeup, timings),
            name=f"webhook-worker-{i}",
        )
        for i in range(64)
    ]
    workers.append(asyncio.create_task(update_stats.log_loop(), name="webhook-stats"))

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
        muse_image = service.images.model == "muse-image"
        image_quality = "model_default" if muse_image else service.images.quality
        return web.json_response({
            "status": "ok",

            "image_primary": (({"provider": "plusvibe", "model": service.images.timeweb.MODEL,
                                "quality": "low", "reserve": ["timeweb", "reapi", "openai"],
                                "size": "1008x1008"}
                               if type(service.images.timeweb).__name__ == "PlusVibeImages" else
                               {"provider": "timeweb", "model": TimewebImages.MODEL,
                                "quality": "low", "reserve": ["reapi", "openai"],
                                "size": "1008x1008"})
                              if getattr(service.images, "timeweb", None) else None),
            "media_download": media_download_stats(),
            "image_fallback": ({"provider":"openai","model":"gpt-image-2.5-sunburst","quality":"low","gift_quality":"low",
                "input_refusal_review":"omni-moderation-latest","via":"existing_openai_tunnel","requests_per_minute":18}
                if getattr(service.images, 'fallback', None) else None),
            "image_provider": settings.image_provider,
            "image_model": service.images.model,
            "image_model_by_theme": ({"channel_template": "gpt-image-2.5-sunburst-official",
                "reference_photo": "gpt-image-2.5-sunburst-official", "default": service.images.model}
                if muse_image else {theme: service.images.model for theme in
                    ("custom", "birthday", "morning", "night", "anniversary", "group_photo", "cleanup", "channel_template", "reference_photo", "channel_post_draft", "default")}),
            "image_results_per_generation": 1,
            "video_model": getattr(service.video, "model", settings.reapi_video_model),
            "video_provider": "plusvibe" if isinstance(service.video, PlusVibeVideoClient) else "reapi",
            "video_duration": 6,
            "video_resolution": VIDEO_RESOLUTION,
            "video_generation_cost": VIDEO_GENERATION_COST,
        "first_animation_gift": {"enabled": ANIMATION_GIFT_ENABLED, "per_user": 1, "additional_gifts": "campaign_entitlements", "balance_debit": 0,
                                 "image_model": "gpt-image-2.5-sunburst-official", "image_quality": "low",
                                 "image_size": "1024x1536", "video_model": "muse-video"},
            "gift_video_fallback": {"enabled": service.animation_gift.video_fallback is not None,
                                    "provider": "seedrouter", "model": "muse-video",
                                    "timeout_seconds": 240, "scope": "gift_only",
                                    "new_gift_chain": ["reapi:muse-video","seedrouter:muse-video","apipool:muse-video-ext","reapi:grok-imagine-1.0-video"],
                                    "legacy_on_primary_error_80003": {"provider": "reapi",
                                        "model": "grok-imagine-1.0-video", "duration": 6,
                                        "resolution": "480p", "balance_debit": 0}},
            "video_audio": False,
            "video_generation_concurrency": service._video_generation_concurrency,
            "image_results_per_generation_by_theme": {"group_photo": 1, "channel_template": 1, "reference_photo": 1, "default": 1},
            "image_result_delivery": "single_message",
            "image_result_quality": image_quality,
            "image_result_quality_by_theme": {theme: ("low" if muse_image and theme in {"channel_template", "reference_photo"} else image_quality)
                for theme in ("group_photo", "channel_template", "reference_photo", "default")},
            "image_result_size_by_theme": ({"channel_template": "1008x1008", "reference_photo": "reference_aspect_ratio", "default": "auto"}
                if muse_image else {"cleanup": "auto", "reference_photo": "reference_aspect_ratio", "default": "1008x1008"}),
            "image_result_size": "auto" if muse_image else "1008x1008",
            "image_result_aspect_ratio": "1:1",
            "image_result_aspect_ratio_by_theme": ({"cleanup": "source_auto", "reference_photo": "reference_aspect_ratio", "default": "1:1"}
                if muse_image else {"cleanup": "source_auto", "reference_photo": "reference_aspect_ratio", "default": "1:1"}),
            "reference_scene_analysis_provider": "timeweb",
            "reference_scene_analysis_model": "gpt-6-luna",
            "image_content_check_stage": "output_only",
            "output_image_check_provider": (response_provider(service.content_safety.vision_model)
                if settings.analysis_provider == "openai" else settings.analysis_provider),
            "output_image_check_model": service.content_safety.vision_model,
            "output_image_check_fallback_model": service.content_safety.fallback_vision_model,
            "output_image_check_fallback_provider": (response_provider(service.content_safety.fallback_vision_model, safety_review=True)
                if settings.analysis_provider == "openai" else settings.analysis_provider),
            "input_photo_check_scope": "video_only",
            "input_photo_check_provider": (response_provider(service.content_safety.vision_model)
                if settings.analysis_provider == "openai" else settings.analysis_provider),
            "input_photo_check_model": service.content_safety.vision_model,
            "input_photo_check_fallback_model": service.content_safety.fallback_vision_model,
            "moderation_provider": "timeweb",
            "moderation_model": "gpt-6.1-sol",
            "webhook_requests_60s": len(recent),
            "webhook_errors_60s": sum(not entry[1] for entry in recent),
            "database_locks_60s": sum(entry[2] for entry in recent),
            "database_lock_60s": (service.db._lock.snapshot()
                                  if hasattr(service.db._lock, "snapshot") else None),
            "database_generation_lock_60s": (
                service.db._gen_lock.snapshot()
                if getattr(service.db, "_gen_lock", None) is not service.db._lock
                and hasattr(getattr(service.db, "_gen_lock", None), "snapshot") else None),
            "database_read_connections": len(getattr(service.db, "read_conns", [])),
            "database_inbox_lock_60s": (
                service.db._inbox_lock.snapshot()
                if getattr(service.db, "_inbox_lock", None) is not service.db._lock
                and hasattr(service.db._inbox_lock, "snapshot") else None),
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
            **navigation_reply_stats(),
            **photo_input_stats(),
            "max_client_60s": client.navigation_request_stats(),
            "webhook_dead_letters": await service.db.webhook_dead_letter_stats(),
            "callback_timings_60s": timings.snapshot(),
        })

    async def webhook_handler(request: web.Request) -> web.Response:
        if request.headers.get("X-Max-Bot-Api-Secret") != settings.webhook_secret:
            raise web.HTTPUnauthorized()
        event_key: str | None = None
        reserved = False
        try:
            update = await request.json()
            if not isinstance(update, dict):
                raise ValueError("Invalid MAX update")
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
                # No await after commit: even a cancelled HTTP request cannot
                # lose the immediate wakeup of its durable inbox row.
                wakeup.notify()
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

    async def banka_webhook(request: web.Request) -> web.Response:
        if service.payments is None:
            raise web.HTTPServiceUnavailable()
        try:
            event = banka.verify_event(
                await request.read(), request.headers.get('X-Webhook-Signature', ''))
            await service.payments.handle_banka_event(*event)
        except (ValueError, TypeError):
            raise web.HTTPBadRequest() from None
        except Exception:
            log.warning('BANKA webhook deferred; waiting for provider retry')
            raise web.HTTPServiceUnavailable() from None
        return web.json_response({'ok': True})

    app = web.Application(client_max_size=2 * 1024 * 1024)
    app.router.add_get("/health", health)
    if image_store is not None:
        app.router.add_get(TemporaryImageStore.PATH + "{token}", image_store.handle)
    app.router.add_post(settings.webhook_path, webhook_handler)
    app.router.add_post('/yookassa/webhook', payment_webhook)
    app.router.add_post('/banka/webhook', banka_webhook)
    service.vk_ads.add_routes(app)
    # Input capability URLs must not be persisted by aiohttp access logging.
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", settings.port)
    await site.start()
    log.info("Webhook server is listening on port %s", settings.port)
    workers.append(asyncio.create_task(wakeup.poll_due_retries(), name="webhook-retry-poll"))
    try:
        await client.ensure_webhook(registration_url(settings.webhook_public_url), settings.webhook_secret)
        await stop.wait()
        # Graceful stop. The HTTP server stays up, so new updates are still
        # stored in the durable inbox and handled after the restart, and
        # providers can still fetch input images. Inbox workers stop taking
        # updates, then running image jobs get time to finish.
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        await service.drain_generations()
    finally:
        await runner.cleanup()
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)


async def async_main() -> None:
    settings = load_settings()
    configure_limit_file(settings.database_path.parent / 'media-download-limit')
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if settings.missing_channel_ids:
        log.warning("Missing channel IDs: %s", ", ".join(settings.missing_channel_ids))
    if not settings.admin_ids:
        log.warning("ADMIN_IDS is empty; /stats will be unavailable")

    db = (PostgresDatabase(settings.database_path, settings.database_url)
          if settings.database_url else Database(settings.database_path))
    await db.connect()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)

    timeout = aiohttp.ClientTimeout(total=60)
    async with (
        aiohttp.ClientSession(timeout=timeout) as session,
        aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(limit=100, limit_per_host=100, force_close=True),
            cookie_jar=aiohttp.DummyCookieJar(),
        ) as media_session,
    ):
        configure_download_session(media_session)
        max_client = MaxClient(settings.max_bot_token, session)
        reapi_limiter = ReAPIRequestLimiter(settings.reapi_requests_per_second)
        image_store = (TemporaryImageStore(settings.webhook_public_url or "")
                       if "reapi" in {settings.image_provider, settings.analysis_provider} else None)
        responses_client = (ReAPIResponsesClient(
            settings.reapi_image_api_key, session, image_store,
            model=settings.reapi_analysis_model, limiter=reapi_limiter,
        ) if settings.analysis_provider == "reapi" else None)
        if settings.image_provider == "reapi":
            image_client = ReAPIImagesClient(
                settings.reapi_image_api_key, session, image_store,
                model=settings.reapi_image_model, quality=settings.image_quality,
                size=settings.image_size, poll_interval=3.0, limiter=reapi_limiter,
            )
        else:
            image_client = OpenAIImagesClient(
                settings.openai_api_key, session, settings.image_model,
                settings.image_quality, settings.image_size,
                max_retries=settings.openai_max_retries,
                retry_base_seconds=settings.openai_retry_base_seconds,
                retry_max_seconds=settings.openai_retry_max_seconds,
            )
        if settings.image_provider == 'reapi' and image_client.model in {'muse-image', 'gpt-image-2.5-sunburst-official'}:
            from .openai_image_fallback import OpenAIImageFallback
            image_client.fallback = OpenAIImageFallback(db, settings.openai_api_key, session, image_client._normalize_output)
            await image_client.fallback.initialize()
        image_client.timeweb = TimewebImages.configured(session)
        if os.getenv('IMAGE_PRIMARY', '').strip().lower() == 'plusvibe':
            # Temporary switch: PlusVibe answers first, Timeweb takes what it cannot.
            from .plusvibe_images import PlusVibeImages
            plusvibe = PlusVibeImages.configured(session, image_client.timeweb)
            if plusvibe is not None:
                image_client.timeweb = plusvibe
                log.info('Image primary switched to PlusVibe model=%s', plusvibe.MODEL)
            else:
                log.warning('IMAGE_PRIMARY=plusvibe ignored: key or Timeweb client is missing')
        log.info("Image provider=%s model=%s quality=%s size=%s concurrency=%s",
                 settings.image_provider, image_client.model, image_client.quality,
                 image_client.size, settings.generation_concurrency)
        content_safety = ContentSafetyClient(
            settings.openai_api_key,
            session,
            vision_model=(settings.reapi_analysis_model if responses_client else settings.content_safety_model),
            fallback_vision_model=(settings.reapi_analysis_model if responses_client else settings.content_safety_fallback_model),
            image_detail=settings.content_safety_image_detail,
            max_retries=min(3, settings.openai_max_retries),
            responses_client=responses_client,
            review_same_model=(responses_client is not None or settings.content_safety_model == settings.content_safety_fallback_model),
        )
        log.info("Content safety provider=%s model=%s fallback=%s",
                 settings.analysis_provider, content_safety.vision_model,
                 content_safety.fallback_vision_model)
        video_client = (
            ReAPIVideoClient(
                settings.reapi_api_key,
                session,
                model=settings.reapi_video_model,
                resolution=settings.reapi_video_resolution,
                aspect_ratio=settings.reapi_video_aspect_ratio,
                max_retries=settings.openai_max_retries, limiter=reapi_limiter,
            )
            if settings.reapi_api_key else None
        )
        if video_client is None:
            log.warning('REAPI_API_KEY is empty; photo animation is disabled')
        video_client = PlusVibeVideoClient.configured(
            session, video_client,
            resolution=settings.reapi_video_resolution,
            aspect_ratio=settings.reapi_video_aspect_ratio,
            max_retries=settings.openai_max_retries,
        )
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
            log.info("Started MAX bot @%s (%s)", me.get("username"), me.get("user_id"))
            if settings.mode == "webhook":
                await _run_webhook(service, max_client, settings, stop, image_store)
            else:
                await _poll(service, max_client, stop)
        finally:
            await service.vk_ads.stop()
            await service.stop()
            await db.close()


def run() -> None:
    asyncio.run(async_main())


if __name__ == "__main__":
    run()
