"""Durable evidence of MAX delivery, replayed before interrupted-job refunds.

This journal contains no image bytes or credentials. A confirmed delivery must
never be treated as an ordinary generation failure merely because PostgreSQL is
temporarily unavailable. Files live on the existing persistent data volume.
"""
from __future__ import annotations

import asyncio
import json
from functools import partial
import logging
import os
from pathlib import Path
import re
import tempfile
import time

log = logging.getLogger(__name__)
_ID = re.compile(r"[A-Za-z0-9_-]{1,160}\Z")
_RETRY_DELAYS = (0.25, 1.0, 3.0)
TIMEWEB_IMAGE_SUBMITTING = "Timeweb image submission in flight"
TIMEWEB_IMAGE_REFUND_REASONS = {
    status: f"Timeweb image HTTP {status}; no result delivered" for status in (502, 503)
}
OPENAI_RESERVE_PENDING = "OpenAI reserve submission in flight; no confirmed result"
OPENAI_RESERVE_REJECTED_STATUSES = frozenset({400, 401, 403, 404, 413, 422, 429})


async def receipt_io(function, *args, **kwargs):
    """Own the disk operation through cancellation, without blocking the loop."""
    from .generation_recovery import wait_uninterrupted
    task = asyncio.create_task(asyncio.to_thread(partial(function, *args, **kwargs)))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await wait_uninterrupted(task)
        raise


def _receipt_path(database_path: Path, kind: str, generation_id: str) -> Path:
    if kind not in {"image", "video"} or not _ID.fullmatch(generation_id):
        raise ValueError("Invalid delivery receipt identity")
    return Path(database_path).parent / "delivery_receipts" / f"{kind}-{generation_id}.json"


def delivery_receipt_exists(database_path: Path, kind: str, generation_id: str) -> bool:
    return _receipt_path(database_path, kind, generation_id).is_file()


def _sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def persist_delivery_receipt(
    database_path: Path,
    kind: str,
    generation_id: str,
    *,
    message_id: str | None,
    output_url: str | None = None,
    provider_credits: int | None = None,
    free_reminder_due_at: int | None = None,
) -> None:
    """Atomically fsync the receipt without an intervening cancellation point."""
    path = _receipt_path(database_path, kind, generation_id)
    previous = _read_receipt(path, kind, generation_id)
    payload = {
        "version": 1, "kind": kind, "generation_id": generation_id,
        "message_id": message_id, "output_url": output_url,
        "provider_credits": provider_credits,
        "free_reminder_due_at": free_reminder_due_at,
        "delivered_at": int(time.time()),
        "result_path": previous.get("result_path") if previous else None,
        "image_count": previous.get("image_count", 1) if previous else 1,
    }
    if previous and previous.get("delivery_mode") == "separate":
        progress = _image_message_progress(previous)
        if len(progress) != 2 or previous.get("submitting_index") is not None:
            raise ValueError("Cannot complete a partially delivered pair")
        payload.update(delivery_mode="separate", message_ids=progress, submitting_index=None,
                       delivery_caption=previous.get("delivery_caption"))
    _write_receipt(path, payload)


def _write_receipt(path: Path, payload: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _sync_directory(path.parent.parent)
    temporary: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent,
            prefix=".delivery-", suffix=".tmp", delete=False,
        ) as stream:
            temporary = stream.name
            os.chmod(temporary, 0o600)
            json.dump(payload, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        temporary = None
        _sync_directory(path.parent)
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)


def persist_uncertain_delivery_receipt(
    database_path: Path, kind: str, generation_id: str, reason: str, *,
    image_bytes: bytes | None = None, output_url: str | None = None,
    provider_task_id: str | None = None, provider_credits: int | None = None,
    delivery_status: str = "uncertain", user_id: int | None = None,
    caption: str | None = None, image_count: int | None = None,
    delivery_mode: str | None = None,
) -> str | None:
    """Keep an unconfirmed send and its result without claiming successful delivery."""
    if delivery_status not in {"ready", "uncertain", "submitting"}:
        raise ValueError("Invalid pending delivery status")
    path = _receipt_path(database_path, kind, generation_id)
    previous = _read_receipt(path, kind, generation_id) or {}
    count = previous.get("image_count", 1) if image_count is None else image_count
    if type(count) is not int or count not in (1, 2) or (kind != "image" and count != 1):
        raise ValueError("Invalid image count")
    result_path = previous.get("result_path")
    if image_bytes is not None and not result_path:
        directory = Path(database_path).parent / "uncertain_results"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        destination = directory / f"{kind}-{generation_id}.png"
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=directory, prefix=".result-", delete=False) as stream:
                temporary = stream.name
                os.chmod(temporary, 0o600)
                stream.write(image_bytes)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
            temporary = None
            _sync_directory(directory)
            _sync_directory(directory.parent)
        finally:
            if temporary is not None:
                Path(temporary).unlink(missing_ok=True)
        result_path = str(destination.resolve())
    payload = {
        "version": 1, "kind": kind, "generation_id": generation_id,
        "delivery_status": delivery_status, "reason": reason[:500],
        "result_path": result_path, "output_url": output_url or previous.get("output_url"),
        "provider_task_id": provider_task_id or previous.get("provider_task_id"),
        "provider_credits": provider_credits if provider_credits is not None else previous.get("provider_credits"),
        "user_id": user_id if user_id is not None else previous.get("user_id"),
        "caption": caption if caption is not None else previous.get("caption"),
        "image_count": count,
        "created_at": int(time.time()),
    }
    if kind == "video" and "video_review" in previous:
        payload["video_review"] = previous["video_review"]
    mode = delivery_mode or previous.get("delivery_mode")
    if mode is not None:
        if mode != "separate" or kind != "image" or count != 2:
            raise ValueError("Invalid separate image delivery")
        ids = _image_message_progress(previous) if previous.get("delivery_mode") else []
        payload.update(delivery_mode=mode, message_ids=ids,
                       submitting_index=previous.get("submitting_index"),
                       delivery_caption=previous.get("delivery_caption"))
    _write_receipt(path, payload)
    return result_path


def persist_result_delivery_intent(
    database_path: Path, kind: str, generation_id: str, *,
    image_bytes: bytes | None = None, output_url: str | None = None,
    provider_task_id: str | None = None, provider_credits: int | None = None,
) -> str | None:
    """Fsync the recoverable result before starting the MAX delivery request."""
    return persist_uncertain_delivery_receipt(
        database_path, kind, generation_id, "MAX delivery was in flight when the process stopped",
        image_bytes=image_bytes, output_url=output_url,
        provider_task_id=provider_task_id, provider_credits=provider_credits,
        delivery_status="submitting",
    )



def persist_ready_result(database_path, kind, generation_id, *, user_id, caption,
                         image_bytes=None, output_url=None, provider_task_id=None,
                         provider_credits=None):
    """Keep approved provider output before optional DB/caption work or MAX I/O."""
    return persist_uncertain_delivery_receipt(
        database_path, kind, generation_id, "Ready result awaiting MAX delivery",
        delivery_status="ready", user_id=user_id, caption=caption,
        image_bytes=image_bytes, output_url=output_url,
        provider_task_id=provider_task_id, provider_credits=provider_credits,
    )


def _second_image_path(database_path, generation_id):
    _receipt_path(database_path, "image", generation_id)
    return Path(database_path).parent / "uncertain_result_variants" / f"image-{generation_id}-2.png"


def persist_ready_images(database_path, generation_id, *, user_id, caption, images):
    """Publish one ready receipt only after BOTH complete PNGs are fsynced."""
    if not isinstance(images, tuple) or len(images) != 2 or not all(isinstance(x, bytes) and x for x in images):
        raise ValueError("Expected two complete image results")
    destination = _second_image_path(database_path, generation_id)
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".pair-", delete=False) as stream:
            temporary = stream.name
            os.chmod(temporary, 0o600)
            stream.write(images[1]); stream.flush(); os.fsync(stream.fileno())
        os.replace(temporary, destination); temporary = None
        _sync_directory(destination.parent)
        _sync_directory(destination.parent.parent)
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)
    return persist_uncertain_delivery_receipt(
        database_path, "image", generation_id, "Ready image pair awaiting MAX delivery",
        delivery_status="ready", user_id=user_id, caption=caption,
        image_bytes=images[0], image_count=2, delivery_mode="separate",
    )


def load_ready_images(database_path, generation_id):
    payload = _read_receipt(_receipt_path(database_path, "image", generation_id), "image", generation_id)
    if payload is None:
        raise ValueError("Missing image receipt")
    count = payload.get("image_count", 1)
    if type(count) is not int or count not in (1, 2):
        raise ValueError("Invalid image count")
    first = load_ready_image(database_path, generation_id)
    return (first,) if count == 1 else (first, _second_image_path(database_path, generation_id).read_bytes())


def ready_results(database_path):
    directory = Path(database_path).parent / "delivery_receipts"
    results = []
    for path in sorted(directory.glob("*.json")):
        kind, separator, generation_id = path.stem.partition("-")
        if not separator:
            raise ValueError("Invalid delivery receipt filename")
        _receipt_path(database_path, kind, generation_id)
        payload = _read_receipt(path, kind, generation_id)
        if payload is not None and payload.get("delivery_status") == "ready":
            if not isinstance(payload.get("user_id"), int) or not isinstance(payload.get("caption"), str):
                raise ValueError("Ready result missing recipient/caption")
            results.append(payload)
    return results


def load_ready_image(database_path, generation_id):
    # Never read an arbitrary path from journal metadata.
    _receipt_path(database_path, "image", generation_id)
    return (Path(database_path).parent / "uncertain_results" / f"image-{generation_id}.png").read_bytes()


def _image_message_progress(payload):
    """Confirmed prefix only: an unknown in-flight message is never replayed."""
    ids = payload.get("message_ids")
    if (payload.get("image_count") != 2 or not isinstance(ids, list) or len(ids) > 2
            or any(not isinstance(mid, str) or not mid for mid in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError("Invalid separate image progress")
    index = payload.get("submitting_index")
    if index is not None and (type(index) is not int or index != len(ids) or index >= 2):
        raise ValueError("Invalid image delivery intent")
    return list(ids)


def separate_image_progress(database_path, generation_id):
    payload = _read_receipt(_receipt_path(database_path, "image", generation_id), "image", generation_id)
    if payload is None or payload.get("delivery_mode") != "separate":
        return None
    _image_message_progress(payload)
    return payload


def prepare_separate_image_delivery(database_path, generation_id, caption):
    path = _receipt_path(database_path, "image", generation_id)
    payload = separate_image_progress(database_path, generation_id)
    if (payload is None or payload.get("delivery_status") != "ready"
            or payload.get("submitting_index") is not None):
        raise ValueError("Separate image pair is not ready")
    if payload.get("delivery_caption") is None:
        payload["delivery_caption"] = caption
        _write_receipt(path, payload)
    elif not isinstance(payload["delivery_caption"], str):
        raise ValueError("Invalid saved image caption")
    return payload


def persist_image_message_intent(database_path, generation_id):
    path = _receipt_path(database_path, "image", generation_id)
    payload = separate_image_progress(database_path, generation_id)
    if payload is None or payload.get("delivery_status") != "ready" or len(payload["message_ids"]) >= 2:
        raise ValueError("Image message is not ready to send")
    payload.update(delivery_status="submitting", submitting_index=len(payload["message_ids"]),
                   reason="Separate MAX image request was in flight when the process stopped")
    _write_receipt(path, payload)


async def begin_image_message(database_path, generation_id):
    from .generation_recovery import wait_uninterrupted
    try:
        await receipt_io(persist_image_message_intent, database_path, generation_id)
    except asyncio.CancelledError:
        await wait_uninterrupted(receipt_io(_restore_ready, database_path, "image", generation_id))
        raise


def confirm_image_message(database_path, generation_id, message_id):
    path = _receipt_path(database_path, "image", generation_id)
    payload = separate_image_progress(database_path, generation_id)
    if (payload is None or payload.get("delivery_status") != "submitting"
            or payload.get("submitting_index") != len(payload["message_ids"])
            or not isinstance(message_id, str) or not message_id or message_id in payload["message_ids"]):
        raise ValueError("Invalid image message confirmation")
    payload["message_ids"].append(message_id)
    payload.update(delivery_status="ready", submitting_index=None)
    _write_receipt(path, payload)


def reset_rejected_image_message(database_path, generation_id):
    payload = separate_image_progress(database_path, generation_id)
    if payload is None or payload.get("delivery_status") != "submitting":
        raise ValueError("No separate image intent to reset")
    _restore_ready(database_path, "image", generation_id)


def _restore_ready(database_path, kind, generation_id):
    path = _receipt_path(database_path, kind, generation_id)
    payload = _read_receipt(path, kind, generation_id)
    if payload is not None and payload.get("delivery_status") == "submitting":
        payload["delivery_status"] = "ready"
        if payload.get("delivery_mode") == "separate":
            payload["submitting_index"] = None
        _write_receipt(path, payload)


async def begin_result_delivery(database_path, kind, generation_id, **kwargs):
    """A cancelled disk write must not claim a MAX request that never started."""
    from .generation_recovery import wait_uninterrupted
    try:
        return await receipt_io(persist_result_delivery_intent, database_path, kind,
                                generation_id, **kwargs)
    except asyncio.CancelledError:
        await wait_uninterrupted(receipt_io(_restore_ready, database_path, kind, generation_id))
        raise


def _remove_saved_result(database_path: Path, kind: str, generation_id: str) -> None:
    # Derive this path from validated identity; never unlink an arbitrary path
    # supplied by a receipt file.
    _receipt_path(database_path, kind, generation_id)
    result = Path(database_path).parent / "uncertain_results" / f"{kind}-{generation_id}.png"
    if result.exists():
        result.unlink()
        _sync_directory(result.parent)


def clear_result_delivery_intent(database_path: Path, kind: str, generation_id: str) -> None:
    """Remove a known rejected send before refunding; preserve uncertain receipts."""
    path = _receipt_path(database_path, kind, generation_id)
    payload = _read_receipt(path, kind, generation_id)
    if payload is not None and payload.get("delivery_status") != "submitting":
        raise ValueError("Cannot clear a confirmed or uncertain delivery as a rejection")
    if payload and payload.get("delivery_mode") == "separate" and _image_message_progress(payload):
        raise ValueError("Cannot refund a partially delivered pair")
    clear_completed_delivery_receipt(database_path, kind, generation_id)


def clear_completed_delivery_receipt(database_path: Path, kind: str, generation_id: str) -> None:
    """Remove recovery files only after a committed success or a known rejection."""
    path = _receipt_path(database_path, kind, generation_id)
    if path.exists():
        path.unlink(missing_ok=True)
        _sync_directory(path.parent)
    _remove_saved_result(database_path, kind, generation_id)
    if kind == "image":
        second = _second_image_path(database_path, generation_id)
        if second.exists():
            second.unlink()
            _sync_directory(second.parent)


def _read_receipt(path: Path, kind: str, generation_id: str) -> dict | None:
    try:
        if path.stat().st_size > 16384:
            raise ValueError("Oversized delivery receipt")
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None  # Another completion/replay already committed this receipt.
    if (not isinstance(payload, dict) or payload.get("version") != 1
            or payload.get("kind") != kind
            or payload.get("generation_id") != generation_id):
        raise ValueError("Delivery receipt identity mismatch")
    return payload


def _timeweb_submission_without_result(database_path, generation_id, payload, reason):
    if (payload is None or payload.get("delivery_status") != "submitting"
            or payload.get("reason") != reason):
        return False
    if any(payload.get(key) is not None for key in (
        "result_path", "output_url", "provider_task_id", "provider_credits", "message_id",
        "message_ids", "delivery_mode", "submitting_index",
    )):
        return False
    data = Path(database_path).parent
    return not any(path.exists() for path in (
        data / "uncertain_results" / f"image-{generation_id}.png",
        _second_image_path(database_path, generation_id),
        data / "openai_image_fallback" / f"image-{generation_id}",
    ))


def mark_timeweb_image_refund(database_path, generation_id, status):
    """Distinguish a recognized HTTP error from an interrupted provider request."""
    reason = TIMEWEB_IMAGE_REFUND_REASONS[status]
    path = _receipt_path(database_path, "image", generation_id)
    payload = _read_receipt(path, "image", generation_id)
    if not _timeweb_submission_without_result(
        database_path, generation_id, payload, TIMEWEB_IMAGE_SUBMITTING,
    ):
        return False
    payload["reason"] = reason
    _write_receipt(path, payload)
    return True


async def stage_timeweb_image_refund(database_path, generation_id):
    """Persist compensation before unblocking the normal idempotent refund."""
    path = _receipt_path(database_path, "image", generation_id)
    payload = await receipt_io(_read_receipt, path, "image", generation_id)
    reason = payload.get("reason") if payload is not None else None
    if reason not in TIMEWEB_IMAGE_REFUND_REASONS.values():
        return False
    if not await receipt_io(
        _timeweb_submission_without_result, database_path, generation_id, payload, reason,
    ):
        return False
    from .generation_recovery import persist_failure_intent
    await persist_failure_intent(database_path, "image", generation_id, reason)
    await receipt_io(_remove_receipt, path)
    return True


def _confirmed_reserve_rejection(database_path, generation_id, payload):
    """Recognize a failed provider POST before any MAX delivery or ready output."""
    if payload.get("reason") != OPENAI_RESERVE_PENDING:
        return None
    if any(payload.get(key) for key in (
        "result_path", "output_url", "provider_task_id", "message_id", "message_ids",
    )):
        return None
    folder = Path(database_path).parent / "openai_image_fallback" / f"image-{generation_id}"
    try:
        saved = json.loads((folder / "attempt.json").read_text())
    except (FileNotFoundError, ValueError):
        return None
    status = saved.get("http_status")
    if (saved.get("state") == "failed" and type(status) is int
            and status in OPENAI_RESERVE_REJECTED_STATUSES
            and not (folder / "result.png").exists()
            and not (Path(database_path).parent / "uncertain_results" / f"image-{generation_id}.png").exists()):
        return status
    return None


async def finalize_delivery_receipt(
    db, kind: str, generation_id: str, *, recover_inflight: bool = False,
) -> int | None:
    """Apply success idempotently; keep durable evidence on any failure/cancel."""
    path = _receipt_path(db.path, kind, generation_id)
    for attempt in range(len(_RETRY_DELAYS) + 1):
        payload = await receipt_io(_read_receipt, path, kind, generation_id)
        if payload is None:
            return None
        try:
            status = payload.get("delivery_status")
            if status == "ready":
                return None  # Only the service sends ready results, never startup refunds.
            if status == "submitting" and not recover_inflight:
                return None  # A live worker still owns this MAX request.
            if status in {"uncertain", "submitting"}:
                if kind == "image":
                    if (payload.get("reason") in TIMEWEB_IMAGE_REFUND_REASONS.values()
                            and await stage_timeweb_image_refund(db.path, generation_id)):
                        return None
                    rejected = await receipt_io(_confirmed_reserve_rejection, db.path, generation_id, payload)
                    if rejected is not None:
                        from .generation_recovery import persist_failure_intent
                        await persist_failure_intent(db.path, kind, generation_id,
                                                     f"OpenAI image reserve rejected HTTP {rejected}")
                        await receipt_io(_remove_receipt, path)
                        return None
                if payload.get("delivery_mode") == "separate":
                    owner = await db.get_generation_receipt_owner(kind, generation_id)
                    if owner is not None:
                        for mid in _image_message_progress(payload):
                            await db.protect_message(mid, int(owner), kind="generated_image")
                await db.mark_generation_delivery_uncertain(
                    kind, generation_id, payload.get("reason") or "MAX delivery not confirmed",
                    output_url=payload.get("output_url"),
                    provider_task_id=payload.get("provider_task_id"),
                    provider_credits=payload.get("provider_credits"),
                    result_path=payload.get("result_path"),
                )
                # Keep per-message evidence for a partially/ambiguously delivered pair.
                if payload.get("delivery_mode") != "separate":
                    await receipt_io(_remove_receipt, path)
                return None
            # Protection and the success transaction are idempotent. Referral
            # notification is queued by that transaction, including on replay.
            message_ids = (_image_message_progress(payload) if payload.get("delivery_mode") == "separate"
                           else [payload.get("message_id")])
            if payload.get("delivery_mode") == "separate" and len(message_ids) != 2:
                raise ValueError("Incomplete separate delivery cannot be committed")
            for message_id in filter(None, message_ids):
                row = await db.get_generation_receipt_owner(kind, generation_id)
                if row is not None:
                    await db.protect_message(
                        message_id, int(row),
                        kind="generated_video" if kind == "video" else "generated_image",
                    )
            if kind == "image":
                referrer_id = await db.complete_generation(
                    generation_id, True,
                    free_reminder_due_at=payload.get("free_reminder_due_at"),
                )
            else:
                referrer_id = await db.complete_video_generation(
                    generation_id, True, output_url=payload.get("output_url"),
                    provider_credits=payload.get("provider_credits"),
                )
            await receipt_io(clear_completed_delivery_receipt, db.path, kind, generation_id)
            return referrer_id
        except Exception:
            if attempt == len(_RETRY_DELAYS):
                raise
            await asyncio.sleep(_RETRY_DELAYS[attempt])
    return None


async def replay_delivery_receipts(db, *, recover_inflight: bool = False) -> None:
    """Must run before startup refunds; a failed replay fails startup closed."""
    directory = Path(db.path).parent / "delivery_receipts"
    for path in await receipt_io(lambda: sorted(directory.glob("*.json"))):
        stem = path.stem
        kind, separator, generation_id = stem.partition("-")
        if not separator:
            raise ValueError("Invalid delivery receipt filename")
        await finalize_delivery_receipt(db, kind, generation_id, recover_inflight=recover_inflight)


def _remove_receipt(path):
    path.unlink(missing_ok=True)
    _sync_directory(path.parent)


def ready_video_review(database_path, generation_id):
    path = _receipt_path(database_path, 'video', generation_id)
    payload = _read_receipt(path, 'video', generation_id)
    if payload is None or payload.get('delivery_status') != 'ready':
        raise ValueError('Missing definitely unsent video receipt')
    return payload.get('video_review')


def save_ready_video_review(database_path, generation_id, review):
    path = _receipt_path(database_path, 'video', generation_id)
    payload = _read_receipt(path, 'video', generation_id)
    if payload is None or payload.get('delivery_status') != 'ready':
        raise ValueError('Cannot save a verdict after delivery started')
    payload['video_review'] = review
    _write_receipt(path, payload)


def clear_rejected_ready_result(database_path, generation_id, *, kind='image'):
    """Only a definitely unsent, reviewed rejection may release its ready receipt."""
    path = _receipt_path(database_path, kind, generation_id)
    payload = _read_receipt(path, kind, generation_id)
    if payload is not None and payload.get('delivery_status') != 'ready':
        raise ValueError('Cannot reject a result after delivery has started')
    if payload and payload.get("delivery_mode") == "separate" and _image_message_progress(payload):
        raise ValueError("Cannot reject a partially delivered pair")
    if kind == 'video' and payload and (payload.get('video_review') or {}).get('blocked') is not True:
        raise ValueError('Cannot reject a video without a rejected verdict')
    clear_completed_delivery_receipt(database_path, kind, generation_id)


def defer_ready_result(database_path, kind, generation_id):
    path = _receipt_path(database_path, kind, generation_id)
    payload = _read_receipt(path, kind, generation_id)
    if payload is None or payload.get('delivery_status') != 'ready':
        raise ValueError('Only a definitely unsent ready result may be deferred')
    count = int(payload.get('delivery_retry_count', 0)) + 1
    payload['delivery_retry_count'] = count
    payload['next_attempt_at'] = int(time.time()) + min(300, 15 * 2 ** min(count - 1, 5))
    _write_receipt(path, payload)
    return payload['next_attempt_at']
