from __future__ import annotations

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

from .max_webhook_ingress import registration_url
from .config import Settings, load_settings
from .support_gateway import SupportGateway
from .vk_ads import VKAds
from .content_safety import ContentSafetyClient
from .db import Database, PostgresDatabase
from .max_client import MaxClient
from .timeweb_images import TimewebImages
from .reapi_images import ReAPIImagesClient, ReferenceMedia
from .openai_responses import OpenAIResponsesClient
from pathlib import Path
from .service import BotService
from .health import HealthMonitor
from .webhook_guard import WebhookAdmissionGuard, guarded_kind
from .yandex_metrica import YandexMetricaClient
from .yookassa import PaymentService, YooKassaClient
from . import banka


log = logging.getLogger(__name__)
WEBHOOK_RECOVERY_INTERVAL_SECONDS = 30
WEBHOOK_IDLE_POLL_SECONDS = 1
WEBHOOK_DELAY_WARNING_SECONDS = 300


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


async def _settle_webhook_update(db, item: dict, processing_error: str | None,
                                 admission_guard: WebhookAdmissionGuard,
                                 stop: asyncio.Event, pending: dict[str, float]) -> None:
    """Retry bookkeeping for this claim; never invoke the user's action again."""
    event_key = str(item['event_key'])
    backoff = .5
    try:
        while not stop.is_set():
            try:
                status = await db.processed_update_status(event_key)
                if status == 'done':
                    await db.finish_webhook_update(event_key)
                    admission_guard.release(event_key, completed=True)
                else:
                    delay = (min(120, 2 ** min(int(item['attempts']), 7))
                             if processing_error else 30)
                    quarantined = await db.finish_webhook_update(
                        event_key, retry_delay=delay,
                        error=processing_error or 'awaiting old processing claim',
                        count_failure=processing_error is not None,
                    )
                    if quarantined:
                        admission_guard.release(event_key, completed=True)
                        log.error('Webhook event quarantined after %s attempts; error=%s',
                                  item['attempts'], processing_error)
                    elif processing_error:
                        log.warning('Webhook handling failed (%s); retry scheduled in %ss',
                                    processing_error, delay)
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                pending.setdefault(event_key, time.monotonic())
                # Exception bodies from database drivers may contain the payload.
                log.warning('Webhook settlement unavailable (%s); retaining current event',
                            type(exc).__name__)
                try:
                    await asyncio.wait_for(stop.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(5, backoff * 2)
    finally:
        pending.pop(event_key, None)


async def _run_webhook(
    service: BotService, client: MaxClient, settings: Settings, stop: asyncio.Event
) -> None:
    assert settings.webhook_public_url and settings.webhook_secret
    webhook_outcomes: deque[tuple[float, bool, bool]] = deque()
    webhook_suppressed: deque[tuple[float, str]] = deque()
    flood_log_at: dict[int, float] = {}
    admission_guard = WebhookAdmissionGuard()
    await service.db.recover_webhook_inbox()

    # A live owner excludes its event from claims and orphan recovery, including
    # when a retry scheduling commit succeeded but its acknowledgement was lost.
    owned_events: set[str] = set()
    pending_settlements: dict[str, float] = {}
    worker_count = 32
    wakeups: asyncio.Queue[None] = asyncio.Queue(maxsize=worker_count)

    async def webhook_worker() -> None:
        while not stop.is_set():
            try:
                item = await service.db.claim_webhook_update(exclude_event_keys=owned_events)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning('Webhook inbox claim failed (%s); retrying', type(exc).__name__)
                await asyncio.sleep(2)
                continue
            if item is None:
                try:
                    async with asyncio.timeout(WEBHOOK_IDLE_POLL_SECONDS):
                        await wakeups.get()
                except TimeoutError:
                    pass
                else:
                    wakeups.task_done()
                continue
            event_key = str(item['event_key'])
            owned_events.add(event_key)
            try:
                processing_error = None
                try:
                    await service.handle_update(json.loads(item['payload']))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    processing_error = type(exc).__name__
                await _settle_webhook_update(
                    service.db, item, processing_error, admission_guard,
                    stop, pending_settlements,
                )
            finally:
                owned_events.discard(event_key)

    async def recover_orphaned_claims() -> None:
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=WEBHOOK_RECOVERY_INTERVAL_SECONDS)
                return
            except asyncio.TimeoutError:
                pass
            try:
                # Pass the live set: Database snapshots it only under its claim
                # lock, so a newly claimed active event cannot be reset.
                recovered = await service.db.recover_webhook_inbox(
                    exclude_event_keys=owned_events,
                )
                if recovered:
                    log.warning('Recovered %s webhook claims without a live owner', recovered)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning('Webhook claim recovery unavailable (%s)', type(exc).__name__)

    workers = [asyncio.create_task(webhook_worker(), name=f"webhook-worker-{i}")
               for i in range(worker_count)]
    recovery_worker = asyncio.create_task(recover_orphaned_claims(), name='webhook-claim-recovery')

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

    monitor = HealthMonitor(service, client, workers)

    async def health(_: web.Request) -> web.Response:
        now = time.monotonic()
        recent = [
            entry for entry in webhook_outcomes
            if now - entry[0] <= 60
        ]
        readiness = await monitor.snapshot()
        async def webhook_database_stats():
            # Both methods acquire the database lock themselves.
            return (await service.db.webhook_inbox_stats(),
                    await service.db.webhook_dead_letter_stats())
        try:
            inbox, dead_letters = await asyncio.wait_for(webhook_database_stats(), 2)
        except Exception:
            inbox = {'available': False}
            dead_letters = {'available': False}
            readiness['status'] = 'degraded'
            readiness['issues'].append('webhook_database_unavailable')
        if inbox.get('total', 0) and inbox.get('oldest_age_s', 0) > WEBHOOK_DELAY_WARNING_SECONDS:
            readiness['status'] = 'degraded'
            readiness['issues'].append('webhook_inbox_delayed')
        settlement_stats = {
            'pending': len(pending_settlements),
            'oldest_age_s': round(max((time.monotonic() - at for at in
                                       pending_settlements.values()), default=0), 1),
        }
        if settlement_stats['pending']:
            readiness['status'] = 'degraded'
            readiness['issues'].append('webhook_settlement_pending')
        return web.json_response({
            **readiness,

            "image_primary": ({"provider": "timeweb", "model": TimewebImages.MODEL,
                               "quality": "low", "reserve": ["reapi", "openai"],
                               "size": "1024x1024"}
                              if getattr(service.images, "timeweb", None) else None),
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
            "partner_posts_active": len(service._partner_creative_tasks) + len(service._get_post_tasks),
            "webhook_inbox": inbox,
            "webhook_settlements": settlement_stats,
            "webhook_dead_letters": dead_letters,
        }, status=200 if readiness['status'] == 'ok' else 503)

    async def webhook_handler(request: web.Request) -> web.Response:
        handler_ms = time.time_ns() // 1_000_000
        if request.headers.get("X-Max-Bot-Api-Secret") != settings.webhook_secret:
            raise web.HTTPUnauthorized()
        event_key: str | None = None
        reserved = False
        outcome = "rejected"
        callback_timing: tuple[int, int, int, int] | None = None
        try:
            update = await request.json()
            if not isinstance(update, dict):
                raise ValueError("Invalid MAX update")
            if update.get("update_type") == "message_callback":
                edge_header = request.headers.get("X-Piksi-Edge-At-Ms", "")
                edge_ms = int(edge_header) if (
                    len(edge_header) == 13 and edge_header.isascii() and edge_header.isdecimal()
                ) else 0
                event_ms = update.get("timestamp")
                callback = update.get("callback")
                click_ms = callback.get("timestamp") if isinstance(callback, dict) else None
                callback_timing = (
                    event_ms if type(event_ms) is int and 10**12 <= event_ms < 10**13 else 0,
                    click_ms if type(click_ms) is int and 10**12 <= click_ms < 10**13 else 0,
                    edge_ms,
                    time.time_ns() // 1_000_000,
                )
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
                outcome = admission
                record_suppression(admission, user_id)
                record_webhook(True)
                return web.json_response({"ok": True})
            reserved = admission == "admitted"
            inserted = await service.db.enqueue_webhook_update(
                event_key, user_id, update,
                max_pending_for_user=20 if guarded_kind(update) else None,
            )
            outcome = "queued" if inserted else "ignored"
            if not inserted:
                admission_guard.release(event_key, completed=False)
            elif not wakeups.full():
                # Keep the wakeup even if a worker hasn't started waiting yet.
                wakeups.put_nowait(None)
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
        finally:
            if callback_timing is not None:
                event_ms, click_ms, edge_ms, decoded_ms = callback_timing
                log.info(
                    "MAX callback intake event_ms=%d click_ms=%d edge_ms=%d handler_ms=%d "
                    "decoded_ms=%d finished_ms=%d outcome=%s",
                    event_ms, click_ms, edge_ms, handler_ms, decoded_ms,
                    time.time_ns() // 1_000_000, outcome,
                )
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
    gateway=SupportGateway(service)
    await gateway.initialize()
    notification_worker=asyncio.create_task(gateway.worker(),name='support-credit-notifications')
    app.router.add_get('/internal/support/health',gateway.health)
    app.router.add_post('/internal/support/credits',gateway.credits)
    app.router.add_get("/health", health)
    app.router.add_get("/media/{name}", service.images.media.serve)
    app.router.add_post(settings.webhook_path, webhook_handler)
    app.router.add_post('/yookassa/webhook', payment_webhook)
    app.router.add_post('/banka/webhook', banka_webhook)
    service.vk_ads.add_routes(app)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", settings.port)
    await site.start()
    log.info("Webhook server is listening on port %s", settings.port)
    try:
        await client.ensure_webhook(registration_url(settings.webhook_public_url), settings.webhook_secret)
        await stop.wait()
    finally:
        notification_worker.cancel()
        await asyncio.gather(notification_worker,return_exceptions=True)
        await runner.cleanup()
        recovery_worker.cancel()
        for worker in workers:
            worker.cancel()
        await asyncio.gather(recovery_worker, *workers, return_exceptions=True)


async def async_main() -> None:
    settings = load_settings()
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
    await db.initialize_reminder_statistics()
    if not await db.reminders_enabled():
        await db.set_reminders_enabled(False)
    log.info('Removed feature cleanup: %s', await db.retire_removed_features())
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)

    timeout = aiohttp.ClientTimeout(total=60)
    # Keep slow media transfers out of the API/checkout connection pool.
    async with (
        aiohttp.ClientSession(timeout=timeout, connector=aiohttp.TCPConnector(limit=64, limit_per_host=32)) as session,
        aiohttp.ClientSession(timeout=timeout, connector=aiohttp.TCPConnector(limit=32, limit_per_host=16)) as media_session,
    ):
        max_client = MaxClient(settings.max_bot_token, session, media_session=media_session)
        reference_media = ReferenceMedia(Path('data/reference_media'), settings.media_public_url)
        reasoning_client = OpenAIResponsesClient(settings.openai_api_key, session)
        image_client = ReAPIImagesClient(
            settings.openai_api_key,
            session,
            settings.image_model,
            settings.analysis_model,
            settings.image_quality,
            settings.image_size,
            reapi_key=settings.reapi_api_key,
            media=reference_media,
            analysis_client=reasoning_client,
            media_session=media_session,
            image_model=settings.reapi_image_model,
            resolution=settings.reapi_image_resolution,
            max_retries=settings.openai_max_retries,
            retry_base_seconds=settings.openai_retry_base_seconds,
            retry_max_seconds=settings.openai_retry_max_seconds,
        )
        image_client.timeweb = TimewebImages.configured(session)
        content_safety = ContentSafetyClient(
            settings.openai_api_key,
            session,
            vision_model=settings.content_safety_model,
            fallback_vision_model=settings.content_safety_fallback_model,
            image_detail=settings.content_safety_image_detail,
            max_retries=min(3, settings.openai_max_retries),
            responses_client=reasoning_client,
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
            content_safety,
            marketing_client=MaxClient(
                settings.max_bot_token, session, request_priority='background',
                marketing_check=db.is_reminder_allowed, media_session=media_session,
            ),
        )
        service.vk_ads = VKAds(db, session)
        await service.vk_ads.start()
        await service.start()
        try:
            me = await max_client.me()
            log.info("Started MAX bot @%s (%s)", me.get("username"), me.get("user_id"))
            if settings.mode == "webhook":
                await _run_webhook(service, max_client, settings, stop)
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
