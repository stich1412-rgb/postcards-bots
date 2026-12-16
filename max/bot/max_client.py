from __future__ import annotations

import asyncio
import hashlib
import io
from PIL import Image
import json
import logging
import os
import re
import time
from collections import Counter, OrderedDict, deque
import tempfile
from contextvars import ContextVar, Token
from contextlib import contextmanager
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp

from .webhook_runtime import record_callback_reply
from .media_download import download_file
from .update_stats import note_api


log = logging.getLogger(__name__)


class MaxAPIError(RuntimeError):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"MAX API {status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message


class MaxDeliveryUncertainError(MaxAPIError):
    """A message request may have succeeded; never replay its POST blindly."""

    def __init__(self, status: int = 0):
        super().__init__(status, "delivery.uncertain", "MAX message delivery was not confirmed")


def message_id_from_response(response: Any) -> str | None:
    """Read ordinary MAX Message wrappers and confirmed callback-edit results."""
    if not isinstance(response, dict):
        return None
    message = response.get("message", response)
    if not isinstance(message, dict):
        return None
    body = message.get("body")
    mid = body.get("mid") if isinstance(body, dict) else None
    if isinstance(mid, str) and mid.strip() and len(mid) <= 512:
        return mid
    return None


def normalize_message_response(response: Any) -> dict[str, Any]:
    if (not isinstance(response, dict) or response.get("success") is False
            or message_id_from_response(response) is None):
        raise MaxDeliveryUncertainError(200)
    return response.get("message", response)


@dataclass
class CallbackMenuEdit:
    callback_id: str
    user_id: int
    message_id: str | None
    owner: asyncio.Task[Any] | None
    current_menu_id: Callable[[], str | None] | None = None
    reply_id: str | None = None
    used: bool = False
    disabled: bool = False


_callback_menu_edit: ContextVar[CallbackMenuEdit | None] = ContextVar(
    "callback_menu_edit", default=None
)


_marketing_guard: ContextVar[Callable[[int], Awaitable[bool]] | None] = ContextVar(
    "marketing_guard", default=None
)


@contextmanager
def marketing_delivery(guard: Callable[[int], Awaitable[bool]]):
    token = _marketing_guard.set(guard)
    try:
        yield
    finally:
        _marketing_guard.reset(token)


_optional_priority: ContextVar[str | None] = ContextVar('optional_max_priority', default=None)


@contextmanager
def optional_request_delivery():
    token = _optional_priority.set('background')
    try:
        yield
    finally:
        _optional_priority.reset(token)


class MaxClient:
    BASE_URL = "https://platform-api2.max.ru"
    DEFAULT_REQUESTS_PER_SECOND = 25.0
    DEFAULT_429_RETRY_DELAYS = (0.5, 1.0, 2.0, 4.0)

    def __init__(
        self,
        token: str,
        session: aiohttp.ClientSession,
        *,
        max_requests_per_second: float = DEFAULT_REQUESTS_PER_SECOND,
        retry_429_delays: tuple[float, ...] = DEFAULT_429_RETRY_DELAYS,
        request_priority: str | None = None,
    ):
        self.token = token
        self.session = session
        self._me: dict[str, Any] | None = None
        self._request_interval = (
            1.0 / max_requests_per_second if max_requests_per_second > 0 else 0.0
        )
        self._request_slot_lock = asyncio.Lock()
        self._next_request_at = 0.0
        self._retry_429_delays = retry_429_delays
        self._limiter_url = os.getenv("MAX_RATE_LIMITER_URL", "").rstrip("/")
        self._request_priority = request_priority or os.getenv("MAX_REQUEST_PRIORITY", "interactive")
        if self._request_priority not in {"interactive", "background"}:
            raise ValueError("Unknown MAX request priority")
        self._limiter_bucket = hashlib.sha256(token.encode()).hexdigest()
        self._limiter_last_warning = 0.0

    def _message_cache(self, name: str) -> OrderedDict:
        cache = getattr(self, name, None)
        if cache is None:
            cache = OrderedDict()
            setattr(self, name, cache)
        return cache

    def _cache_message(self, name: str, message_id: str, ttl: float, maximum: int) -> None:
        cache = self._message_cache(name)
        cache[message_id] = time.monotonic() + ttl
        cache.move_to_end(message_id)
        while len(cache) > maximum:
            cache.popitem(last=False)

    def _message_cached(self, name: str, message_id: str) -> bool:
        cache = self._message_cache(name)
        if cache.get(message_id, 0) > time.monotonic():
            return True
        cache.pop(message_id, None)
        return False

    def message_is_retired(self, message_id: str) -> bool:
        return self._message_cached('_retired_messages', message_id)

    def _retire_message(self, message_id: str) -> None:
        self._cache_message('_retired_messages', message_id, 86400, 20000)

    def _menu_edit_blocked(self, message_id: str) -> bool:
        return self.message_is_retired(message_id) or self._message_cached('_uneditable_menus', message_id)

    def _note_navigation_request(self, kind: str) -> None:
        samples = getattr(self, '_navigation_request_samples', None)
        if samples is None:
            samples = deque(maxlen=8192)
            self._navigation_request_samples = samples
        samples.append((time.monotonic(), kind))

    def navigation_request_stats(self) -> dict:
        samples = getattr(self, '_navigation_request_samples', ())
        cutoff = time.monotonic() - 60
        counts = Counter(kind for at, kind in samples if at >= cutoff)
        return {'requests': {k:v for k,v in counts.items() if k.startswith(('GET ', 'POST ', 'PUT ', 'DELETE '))},
                'events': {k:v for k,v in counts.items() if not k.startswith(('GET ', 'POST ', 'PUT ', 'DELETE '))}}

    async def _shared_limiter_call(self, path: str, payload: dict) -> None:
        """Fail closed while the private scheduler recovers; never bypass it."""
        backoff = .25
        while True:
            try:
                async with self.session.post(
                    self._limiter_url + path,
                    json={"bucket": self._limiter_bucket, **payload},
                    timeout=aiohttp.ClientTimeout(total=15, connect=2),
                ) as response:
                    response.raise_for_status()
                    result = await response.json()
                    if not isinstance(result, dict) or result.get("ok") is not True:
                        raise aiohttp.ClientError("Invalid MAX scheduler acknowledgement")
                return
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                if self.session.closed:
                    raise
                now = asyncio.get_running_loop().time()
                if now - self._limiter_last_warning >= 30:
                    log.warning("MAX scheduler unavailable; waiting without sending API requests")
                    self._limiter_last_warning = now
                await asyncio.sleep(backoff)
                backoff = min(3, backoff * 2)

    async def _wait_for_request_slot(self, dialog_id: int | None = None) -> None:
        """Use one scheduler across processes when configured, local pacing otherwise."""
        if self._limiter_url:
            payload: dict[str, Any] = {"priority": _optional_priority.get() or self._request_priority}
            if dialog_id is not None:
                payload["dialog"] = str(dialog_id)
            await self._shared_limiter_call("/acquire", payload)
            return
        if self._request_interval <= 0:
            return
        async with self._request_slot_lock:
            loop = asyncio.get_running_loop()
            delay = self._next_request_at - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
            now = loop.time()
            self._next_request_at = max(self._next_request_at, now) + self._request_interval

    @staticmethod
    def _retry_after_seconds(value: str | None) -> float:
        if not value:
            return 0.0
        try:
            return max(0.0, float(value))
        except ValueError:
            return 0.0

    async def _request(
        self,
        method: str,
        path: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        delivery = method.upper() == "POST" and path in {"/messages", "/answers"}
        try:
            payload = await self._request_raw(method, path, **kwargs)
        except MaxAPIError as exc:
            if delivery and exc.status >= 500:
                raise MaxDeliveryUncertainError(exc.status) from None
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError):
            if delivery:
                raise MaxDeliveryUncertainError() from None
            raise
        if method.upper() == "POST" and path == "/messages":
            return normalize_message_response(payload)
        if delivery and (not isinstance(payload, dict)
                         or not isinstance(payload.get("success"), bool)):
            raise MaxDeliveryUncertainError(200)
        return payload

    async def _request_raw(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | list[tuple[str, str]] | None = None,
        json: dict[str, Any] | None = None,
        timeout: aiohttp.ClientTimeout | None = None,
        dialog_id: int | None = None,
    ) -> dict[str, Any]:
        headers = {"Authorization": self.token}
        attempt = 0
        while True:
            _slot_started = time.monotonic()
            await self._wait_for_request_slot(dialog_id)
            _slot_wait = time.monotonic() - _slot_started
            guard = _marketing_guard.get()
            if guard is not None and method.upper() == 'POST' and path == '/messages':
                recipient = dict(params or {}).get('user_id')
                if recipient is None:
                    raise ValueError('Marketing delivery requires an explicit user_id')
                if not await guard(int(recipient)):
                    raise MaxAPIError(403, 'marketing.opted_out', 'User opted out of marketing')
            route = path if path in {'/messages','/answers','/uploads','/me'} else '/other'
            if path == '/answers':
                route += ':menu' if isinstance(json, dict) and 'message' in json else ':ack'
            self._note_navigation_request(method.upper() + ' ' + route)
            _http_started = time.monotonic()
            try:
                async with self.session.request(
                    method,
                    f"{self.BASE_URL}{path}",
                    params=params,
                    json=json,
                    headers=headers,
                    timeout=timeout if timeout is not None else aiohttp.ClientTimeout(total=60),
                ) as response:
                    try:
                        payload = await response.json(content_type=None)
                    except (aiohttp.ClientError, asyncio.TimeoutError):
                        raise
                    except Exception:
                        if method.upper() == "POST" and path in {"/messages", "/answers"}:
                            # Do not attempt to decode the same malformed body again:
                            # invalid UTF-8 must remain an uncertain send as well.
                            payload = {"code": "invalid_response", "message": "Invalid MAX response"}
                        else:
                            payload = {"message": (await response.text())[:300]}
                    status = response.status
                    retry_after = self._retry_after_seconds(
                        response.headers.get("Retry-After")
                    )
            except (aiohttp.ClientError, asyncio.TimeoutError):
                note_api(method.upper() + ' ' + route, _slot_wait, time.monotonic() - _http_started)
                if method.upper() == 'POST' and path in {'/messages', '/answers'}:
                    # An accepted send may lose its response. Do not replay it.
                    raise MaxDeliveryUncertainError() from None
                raise
            note_api(method.upper() + ' ' + route, _slot_wait, time.monotonic() - _http_started)

            if status == 429 and self._limiter_url:
                cooldown_payload: dict[str, Any] = {
                    "seconds": min(300, max(.5, retry_after,
                        self._retry_429_delays[min(attempt, len(self._retry_429_delays) - 1)]
                        if self._retry_429_delays else .5)),
                }
                if dialog_id is not None:
                    cooldown_payload["dialog"] = str(dialog_id)
                await self._shared_limiter_call("/cooldown", cooldown_payload)

            if status == 429 and attempt < len(self._retry_429_delays):
                delay = min(
                    30.0,
                    max(self._retry_429_delays[attempt], retry_after),
                )
                attempt += 1
                log.warning(
                    "MAX API rate limit; retrying %s %s in %.1fs (attempt %s/%s)",
                    method,
                    path,
                    delay,
                    attempt,
                    len(self._retry_429_delays),
                )
                await asyncio.sleep(delay)
                continue

            if status >= 400:
                raise MaxAPIError(
                    status,
                    str(payload.get("code", "unknown")) if isinstance(payload, dict) else "invalid_response",
                    str(payload.get("message", "Unknown error")) if isinstance(payload, dict) else "Invalid error response",
                )
            return payload

    async def me(self) -> dict[str, Any]:
        if self._me is None:
            self._me = await self._request("GET", "/me")
        return self._me

    async def get_message(self, message_id: str) -> dict[str, Any]:
        try:
            return await self._request("GET", f"/messages/{message_id}")
        except MaxAPIError as exc:
            if exc.status == 404 and exc.code in {'not.found', 'message.not.found'}:
                self._retire_message(message_id)
            raise

    async def send_message(
        self,
        user_id: int,
        text: str,
        attachments: list[dict[str, Any]] | None = None,
        *,
        disable_link_preview: bool = True,
    ) -> dict[str, Any]:
        # Link previews are disabled globally. Keep the keyword in the signature
        # for compatibility with older call sites, but never allow a message to
        # opt back in accidentally.
        del disable_link_preview
        body: dict[str, Any] = {"text": text, "format": "markdown"}
        if attachments:
            body["attachments"] = attachments
        edit = _callback_menu_edit.get()
        if edit is not None and (edit.user_id != user_id or edit.owner is not asyncio.current_task()):
            edit = None
        if edit is not None and edit.message_id and (
            self._menu_edit_blocked(edit.message_id)
            or (edit.current_menu_id is not None and edit.current_menu_id() != edit.message_id)
        ):
            edit.disabled = True
            self._note_navigation_request('menu_edit_skipped_known_source')
        if (
            edit is not None and edit.message_id and not edit.used and not edit.disabled
        ):
            # A callback answer can acknowledge the tap and replace its menu in
            # one MAX request. Explicit [] removes the previous image/keyboard.
            edited_body = {**body, "attachments": attachments or [], "notify": False}
            declined_status, declined_code = 200, 'unsuccessful'
            try:
                result = await self._request(
                    "POST", "/answers",
                    params={"callback_id": edit.callback_id,
                            "disable_link_preview": "true"},
                    json={"message": edited_body},
                    dialog_id=user_id,
                )
            except MaxAPIError as exc:
                if exc.status not in {400, 404, 405} or exc.code == "attachment.not.ready":
                    raise
                declined_status, declined_code = exc.status, exc.code
                result = {"success": False}
            if result.get("success") is not True and isinstance(result.get('code'), str):
                declined_code = result['code']
            if result.get("success") is True:
                edit.used = True
                edit.reply_id = edit.message_id
                record_callback_reply(user_id)
                return {"body": {"mid": edit.message_id}}
            # A stale or unsupported edit should not hide the next menu.
            edit.disabled = True
            self._cache_message('_uneditable_menus', edit.message_id, 60, 5000)
            self._note_navigation_request('menu_edit_declined')
            code = re.sub(r'[^a-zA-Z0-9_.-]', '_', str(declined_code))[:80]
            log.info("MAX callback edit declined; using a new menu message status=%s code=%s",
                     declined_status, code)
        result = await self._request(
            "POST",
            "/messages",
            params={"user_id": user_id, "disable_link_preview": "true"},
            json=body,
            dialog_id=user_id,
        )
        normalized = normalize_message_response(result)
        if edit is not None and edit.reply_id is None:
            edit.reply_id = message_id_from_response(normalized)
        record_callback_reply(user_id)
        return normalized

    async def answer_callback(
        self, callback_id: str, notification: str = "Готово", *,
        user_id: int | None = None,
    ) -> None:
        await self._request(
            "POST",
            "/answers",
            params={"callback_id": callback_id},
            json={"notification": notification} if notification else {},
            dialog_id=user_id,
        )

    def begin_callback_menu_edit(
        self, callback_id: str, user_id: int, message_id: str | None,
        *, current_menu_id: Callable[[], str | None] | None = None,
    ) -> Token[CallbackMenuEdit | None]:
        return _callback_menu_edit.set(
            CallbackMenuEdit(callback_id, user_id, message_id, asyncio.current_task(), current_menu_id)
        )

    @staticmethod
    def callback_menu_edit_used() -> bool:
        edit = _callback_menu_edit.get()
        return bool(edit and edit.used)

    @staticmethod
    def callback_menu_reply_id() -> str | None:
        edit = _callback_menu_edit.get()
        return edit.reply_id if edit is not None else None

    @staticmethod
    def end_callback_menu_edit(token: Token[CallbackMenuEdit | None]) -> None:
        _callback_menu_edit.reset(token)

    @staticmethod
    def clear_callback_menu_edit() -> None:
        _callback_menu_edit.set(None)

    async def edit_message(
        self, message_id: str, text: str, attachments: list[dict[str, Any]]
    ) -> bool:
        result = await self._request(
            "PUT", "/messages", params={"message_id": message_id},
            json={"text": text, "format": "markdown", "attachments": attachments,
                  "notify": False},
        )
        return result.get("success") is True

    async def delete_message(self, message_id: str) -> bool:
        if self.message_is_retired(message_id):
            self._note_navigation_request('cleanup_skipped_retired')
            return True
        try:
            payload = await self._request("DELETE", "/messages", params={"message_id": message_id})
        except MaxAPIError as exc:
            if exc.status == 404 and exc.code in {'not.found', 'message.not.found'}:
                self._retire_message(message_id)
                return True
            raise
        confirmed = bool(payload.get("success"))
        if confirmed:
            self._retire_message(message_id)
        return confirmed

    async def is_channel_member(self, chat_id: int, user_id: int) -> bool:
        return user_id in await self.channel_members(chat_id, [user_id])

    async def channel_members(self, chat_id: int, user_ids: list[int]) -> set[int]:
        if not user_ids:
            return set()
        payload = await self._request(
            "GET",
            f"/chats/{chat_id}/members",
            params=[("user_ids", str(user_id)) for user_id in user_ids],
        )
        return {
            int(member["user_id"])
            for member in payload.get("members", [])
            if member.get("user_id") is not None
        }

    async def get_updates(self, marker: int | None) -> dict[str, Any]:
        params: dict[str, Any] = {
            "limit": 100,
            "timeout": 30,
            "types": "bot_started,message_created,message_callback,bot_added,bot_removed",
        }
        if marker is not None:
            params["marker"] = marker
        return await self._request(
            "GET", "/updates", params=params, timeout=aiohttp.ClientTimeout(total=40)
        )

    async def webhook_subscriptions(self) -> list[dict[str, Any]]:
        payload = await self._request("GET", "/subscriptions")
        return list(payload.get("subscriptions", []))

    async def ensure_webhook(self, url: str, secret: str) -> None:
        subscriptions = await self.webhook_subscriptions()
        if any(subscription.get("url") == url for subscription in subscriptions):
            log.info("MAX webhook is already registered")
            return
        await self._request(
            "POST",
            "/subscriptions",
            json={
                "url": url,
                "update_types": [
                    "bot_started",
                    "message_created",
                    "message_callback",
                    "bot_added",
                    "bot_removed",
                ],
                "secret": secret,
            },
        )
        log.info("MAX webhook registered")

    async def download_image(self, url: str, max_bytes: int = 20 * 1024 * 1024) -> tuple[bytes, str]:
        async with self.session.get(url, timeout=aiohttp.ClientTimeout(total=60)) as response:
            response.raise_for_status()
            content_length = int(response.headers.get("Content-Length", "0") or 0)
            if content_length > max_bytes:
                raise ValueError("Изображение слишком большое (максимум 20 МБ)")
            data = bytearray()
            async for chunk in response.content.iter_chunked(64 * 1024):
                data.extend(chunk)
                if len(data) > max_bytes:
                    raise ValueError("Изображение слишком большое (максимум 20 МБ)")
            content_type = response.headers.get("Content-Type", "image/jpeg").split(";", 1)[0]
            result = bytes(data)
            # Document downloads commonly use application/octet-stream. Determine
            # the real image MIME from bytes, never from the supplied filename.
            if (result.startswith(b'\x89PNG\r\n\x1a\n') or result.startswith(b'\xff\xd8\xff')
                    or not content_type.lower().startswith('image/')):
                content_type = await asyncio.to_thread(self._verified_photo_mime, result)
            return result, content_type

    @staticmethod
    def _verified_photo_mime(data: bytes) -> str:
        try:
            with Image.open(io.BytesIO(data)) as photo:
                if photo.format not in {'PNG', 'JPEG'}:
                    raise ValueError('Пришлите изображение в формате PNG или JPG')
                mime = 'image/png' if photo.format == 'PNG' else 'image/jpeg'
                photo.verify()
                return mime
        except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
            raise ValueError('Не удалось прочитать PNG/JPG. Пришлите другое фото') from exc

    async def upload_image(self, image: bytes, filename: str = "postcard.png") -> str:
        endpoint = await self._request("POST", "/uploads", params={"type": "image"})
        upload_url = endpoint["url"]
        form = aiohttp.FormData()
        form.add_field("data", image, filename=filename, content_type="image/png")
        async with self.session.post(
            upload_url, data=form, timeout=aiohttp.ClientTimeout(total=120)
        ) as response:
            try:
                payload = await response.json(content_type=None)
            except Exception:
                raise RuntimeError(f"MAX upload failed with HTTP {response.status}") from None
            if response.status >= 400:
                raise RuntimeError(f"MAX upload failed with HTTP {response.status}")
        token = self._extract_upload_token(endpoint, payload)
        if not token:
            raise RuntimeError("MAX upload response does not contain an attachment token")
        return token

    async def upload_file(
        self,
        path: Path,
        content_type: str = "application/octet-stream",
    ) -> str:
        endpoint = await self._request("POST", "/uploads", params={"type": "file"})
        upload_url = endpoint["url"]
        form = aiohttp.FormData()
        file_handle = path.open("rb")
        form.add_field(
            "data",
            file_handle,
            filename=path.name,
            content_type=content_type,
        )
        try:
            async with self.session.post(
                upload_url, data=form, timeout=aiohttp.ClientTimeout(total=300)
            ) as response:
                try:
                    payload = await response.json(content_type=None)
                except Exception:
                    raise RuntimeError(
                        f"MAX file upload failed with HTTP {response.status}"
                    ) from None
                if response.status >= 400:
                    raise RuntimeError(
                        f"MAX file upload failed with HTTP {response.status}"
                    )
        finally:
            file_handle.close()
        token = self._extract_upload_token(endpoint, payload)
        if not token:
            raise RuntimeError("MAX file upload response does not contain an attachment token")
        return token

    async def upload_video_from_url(
        self,
        source_url: str,
        *,
        filename: str = "animated-photo.mp4",
        max_bytes: int = 250 * 1024 * 1024,
        silent: bool = False,
        before_upload: Callable[[Path], Awaitable[None]] | None = None,
    ) -> str:
        """Download an MP4 temporarily and upload it to MAX with a known length."""
        temp = tempfile.NamedTemporaryFile(
            prefix="maxbot-video-", suffix=".mp4", delete=False
        )
        temp_path = Path(temp.name)
        temp.close()
        try:
            await download_file(self.session, source_url, temp_path, max_bytes=max_bytes)

            if silent:
                from .silent_video import remove_audio
                await remove_audio(temp_path)

            if before_upload is not None:
                await before_upload(temp_path)

            endpoint = await self._request(
                "POST", "/uploads", params={"type": "video"}
            )
            upload_url = endpoint["url"]
            file_handle = temp_path.open("rb")
            form = aiohttp.FormData()
            form.add_field(
                "data",
                file_handle,
                filename=filename,
                content_type="video/mp4",
            )
            try:
                async with self.session.post(
                    upload_url,
                    data=form,
                    timeout=aiohttp.ClientTimeout(total=900),
                ) as response:
                    body = await response.text()
                    if response.status >= 400:
                        raise RuntimeError(
                            f"MAX video upload failed with HTTP {response.status}: "
                            f"{body[:300]}"
                        )
                    try:
                        payload = json.loads(body) if body else {}
                    except json.JSONDecodeError:
                        # Video uploads commonly return XML such as <retval>1</retval>;
                        # the attachment token is already present in the endpoint.
                        payload = {}
            finally:
                file_handle.close()

            token = self._extract_upload_token(endpoint, payload)
            if not token:
                raise RuntimeError(
                    "MAX video upload response does not contain an attachment token"
                )
            return token
        finally:
            temp_path.unlink(missing_ok=True)

    async def upload_video_file(self, path: Path) -> str:
        """Upload a local MP4 as a playable MAX video attachment."""
        endpoint = await self._request("POST", "/uploads", params={"type": "video"})
        upload_url = endpoint["url"]
        form = aiohttp.FormData()
        file_handle = path.open("rb")
        form.add_field(
            "data",
            file_handle,
            filename=path.name,
            content_type="video/mp4",
        )
        try:
            async with self.session.post(
                upload_url,
                data=form,
                timeout=aiohttp.ClientTimeout(total=900),
            ) as response:
                body = await response.text()
                if response.status >= 400:
                    raise RuntimeError(
                        f"MAX video upload failed with HTTP {response.status}: "
                        f"{body[:300]}"
                    )
                try:
                    payload = json.loads(body) if body else {}
                except json.JSONDecodeError:
                    payload = {}
        finally:
            file_handle.close()

        token = self._extract_upload_token(endpoint, payload)
        if not token:
            raise RuntimeError(
                "MAX video upload response does not contain an attachment token"
            )
        return token

    @staticmethod
    def _extract_upload_token(
        endpoint: dict[str, Any], payload: dict[str, Any]
    ) -> str | None:
        """Handle documented upload response shapes returned by MAX."""
        for candidate in (payload.get("token"), endpoint.get("token")):
            if isinstance(candidate, str) and candidate:
                return candidate

        photos = payload.get("photos")
        if isinstance(photos, dict):
            for photo in photos.values():
                if isinstance(photo, dict):
                    candidate = photo.get("token")
                    if isinstance(candidate, str) and candidate:
                        return candidate
        return None

    async def send_image(
        self,
        user_id: int,
        image: bytes,
        caption: str,
        extra_attachments: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        token = await self.upload_image(image)
        return await self.send_image_token(user_id, token, caption, extra_attachments)

    async def send_image_token(
        self,
        user_id: int,
        token: str,
        caption: str,
        extra_attachments: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        attachment = [{"type": "image", "payload": {"token": token}}]
        if extra_attachments:
            attachment.extend(extra_attachments)
        for delay in (0, 1, 2, 4):
            if delay:
                await asyncio.sleep(delay)
            try:
                return await self.send_message(user_id, caption, attachment)
            except MaxAPIError as exc:
                if exc.code != "attachment.not.ready" or delay == 4:
                    raise
        raise RuntimeError("MAX image delivery retry loop ended unexpectedly")

    async def send_channel_image_token(
        self,
        chat_id: int,
        token: str,
        caption: str,
        extra_attachments: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        attachments = [{"type": "image", "payload": {"token": token}}]
        attachments.extend(extra_attachments or [])
        for delay in (0, 1, 2, 4):
            if delay:
                await asyncio.sleep(delay)
            try:
                return await self._request(
                    "POST", "/messages",
                    params={"chat_id": chat_id, "disable_link_preview": "true"},
                    json={"text": caption, "format": "markdown", "attachments": attachments},
                )
            except MaxAPIError as exc:
                if exc.code != "attachment.not.ready" or delay == 4:
                    raise
        raise RuntimeError("MAX channel image delivery ended unexpectedly")

    async def send_video_url(
        self,
        user_id: int,
        video_url: str,
        caption: str,
        extra_attachments: list[dict[str, Any]] | None = None,
        *, silent: bool = False,
        before_send: Callable[[], Awaitable[None]] | None = None,
        before_upload: Callable[[Path], Awaitable[None]] | None = None,
    ) -> dict[str, Any]:
        token = await self.upload_video_from_url(
            video_url, silent=silent, before_upload=before_upload
        )
        attachments: list[dict[str, Any]] = [
            {"type": "video", "payload": {"token": token}}
        ]
        if extra_attachments:
            attachments.extend(extra_attachments)
        if before_send is not None:
            await before_send()
        for delay in (0, 2, 5, 10, 20, 40, 60):
            if delay:
                await asyncio.sleep(delay)
            try:
                return await self.send_message(user_id, caption, attachments)
            except MaxAPIError as exc:
                if exc.code != "attachment.not.ready" or delay == 60:
                    raise
        raise RuntimeError("MAX video delivery retry loop ended unexpectedly")

    async def send_video_token(
        self,
        user_id: int,
        token: str,
        caption: str,
        extra_attachments: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        attachments: list[dict[str, Any]] = [
            {"type": "video", "payload": {"token": token}}
        ]
        if extra_attachments:
            attachments.extend(extra_attachments)
        for delay in (0, 2, 5, 10, 20, 40, 60):
            if delay:
                await asyncio.sleep(delay)
            try:
                return await self.send_message(user_id, caption, attachments)
            except MaxAPIError as exc:
                if exc.code != "attachment.not.ready" or delay == 60:
                    raise
        raise RuntimeError("MAX video delivery retry loop ended unexpectedly")

    async def send_file(
        self, user_id: int, path: Path, caption: str,
        *, content_type: str = "application/zip",
    ) -> None:
        token = await self.upload_file(path, content_type)
        attachment = [{"type": "file", "payload": {"token": token}}]
        for delay in (0, 1, 2, 4):
            if delay:
                await asyncio.sleep(delay)
            try:
                await self.send_message(user_id, caption, attachment)
                return
            except MaxAPIError as exc:
                if exc.code != "attachment.not.ready" or delay == 4:
                    raise
