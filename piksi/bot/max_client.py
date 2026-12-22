from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import tempfile
from collections.abc import Awaitable, Callable
from contextvars import ContextVar, Token
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp


log = logging.getLogger(__name__)


class MaxAPIError(RuntimeError):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"MAX API {status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message


class ImageDownloadError(RuntimeError):
    """Safe download failure: no source URL, signed query, or response body."""

    def __init__(self, code: str, *, status: int | None = None):
        self.code = code
        self.status = status
        super().__init__('Image download failed: ' + code +
                         (f' (HTTP {status})' if status is not None else ''))


class MarketingOptedOut(RuntimeError):
    """A marketing send was stopped before dispatch because the recipient opted out."""


@dataclass
class CallbackMenuEdit:
    callback_id: str
    user_id: int
    message_id: str
    owner: asyncio.Task[Any] | None
    used: bool = False
    disabled: bool = False


_callback_menu_edit: ContextVar[CallbackMenuEdit | None] = ContextVar(
    "callback_menu_edit", default=None
)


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
        marketing_check: Callable[[int], Awaitable[bool]] | None = None,
        media_session: aiohttp.ClientSession | None = None,
    ):
        self.token = token
        self.session = session
        self._media_session = media_session
        self._marketing_check = marketing_check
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
        self._limiter_wait_started: dict[object, float] = {}
        self._limiter_unavailable_since: float | None = None

    @property
    def media_session(self):
        return self._media_session or self.session

    def scheduler_wait_state(self) -> dict:
        now = asyncio.get_running_loop().time()
        return {'active_waits': len(self._limiter_wait_started),
                'longest_wait_s': round(max((now - at for at in self._limiter_wait_started.values()), default=0), 2),
                'unavailable_for_s': round(now - self._limiter_unavailable_since, 2) if self._limiter_unavailable_since is not None else 0}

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
                self._limiter_unavailable_since = None
                return
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                if self.session.closed:
                    raise
                now = asyncio.get_running_loop().time()
                if self._limiter_unavailable_since is None:
                    self._limiter_unavailable_since = now
                if now - self._limiter_last_warning >= 30:
                    log.warning("MAX scheduler unavailable; waiting without sending API requests")
                    self._limiter_last_warning = now
                await asyncio.sleep(backoff)
                backoff = min(3, backoff * 2)

    async def _wait_for_request_slot(self, dialog_id: int | None = None) -> None:
        """Use one scheduler across processes when configured, local pacing otherwise."""
        if self._limiter_url:
            payload: dict[str, Any] = {"priority": self._request_priority}
            if dialog_id is not None:
                payload["dialog"] = str(dialog_id)
            marker = object()
            self._limiter_wait_started[marker] = asyncio.get_running_loop().time()
            try:
                await self._shared_limiter_call("/acquire", payload)
            finally:
                self._limiter_wait_started.pop(marker, None)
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
        *,
        params: dict[str, Any] | list[tuple[str, str]] | None = None,
        json: dict[str, Any] | None = None,
        timeout: aiohttp.ClientTimeout | None = None,
        dialog_id: int | None = None,
    ) -> dict[str, Any]:
        headers = {"Authorization": self.token}
        marketing_send = self._marketing_check is not None and method == 'POST' and path == '/messages'
        if marketing_send and dialog_id is None:
            raise ValueError('Marketing requires a recipient user ID')
        attempt = 0
        while True:
            await self._wait_for_request_slot(dialog_id)
            # Recheck after the shared rate limiter and before every HTTP attempt.
            if marketing_send and not await self._marketing_check(dialog_id):
                raise MarketingOptedOut('Recipient opted out of marketing')
            async with self.session.request(
                method,
                f"{self.BASE_URL}{path}",
                params=params,
                json=json,
                headers=headers,
                timeout=timeout,
            ) as response:
                try:
                    payload = await response.json(content_type=None)
                except Exception:
                    payload = {"message": (await response.text())[:300]}
                status = response.status
                retry_after = self._retry_after_seconds(
                    response.headers.get("Retry-After")
                )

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
                    str(payload.get("code", "unknown")),
                    str(payload.get("message", "Unknown error")),
                )
            return payload

    async def me(self) -> dict[str, Any]:
        if self._me is None:
            self._me = await self._request("GET", "/me")
        return self._me

    async def get_message(self, message_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/messages/{message_id}")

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
        if (
            edit is not None and not edit.used and not edit.disabled and edit.user_id == user_id
            and edit.owner is asyncio.current_task()
        ):
            # A callback answer can acknowledge the tap and replace its menu in
            # one MAX request. Explicit [] removes the previous image/keyboard.
            edited_body = {**body, "attachments": attachments or [], "notify": False}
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
                result = {"success": False}
            if result.get("success") is True:
                edit.used = True
                return {"body": {"mid": edit.message_id}}
            # A stale or unsupported edit should not hide the next menu.
            edit.disabled = True
            log.warning("MAX callback edit declined; using a new menu message")
        return await self._request(
            "POST",
            "/messages",
            params={"user_id": user_id, "disable_link_preview": "true"},
            json=body,
            dialog_id=user_id,
        )

    async def answer_callback(
        self, callback_id: str, notification: str = "Готово", *,
        user_id: int | None = None,
    ) -> None:
        await self._request(
            "POST",
            "/answers",
            params={"callback_id": callback_id},
            json={"notification": notification},
            dialog_id=user_id,
        )

    def begin_callback_menu_edit(
        self, callback_id: str, user_id: int, message_id: str
    ) -> Token[CallbackMenuEdit | None]:
        return _callback_menu_edit.set(
            CallbackMenuEdit(callback_id, user_id, message_id, asyncio.current_task())
        )

    @staticmethod
    def callback_menu_edit_used() -> bool:
        edit = _callback_menu_edit.get()
        return bool(edit and edit.used)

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
        payload = await self._request(
            "DELETE",
            "/messages",
            params={"message_id": message_id},
        )
        return bool(payload.get("success"))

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

    async def channel_member_join_time(self, chat_id: int, user_id: int) -> int | None:
        """Unix seconds when the user joined; 0 if MAX omits it; None if not a member."""
        payload = await self._request(
            "GET",
            f"/chats/{chat_id}/members",
            params=[("user_ids", str(user_id))],
        )
        for member in payload.get("members", []):
            if member.get("user_id") is not None and int(member["user_id"]) == user_id:
                joined = member.get("join_time")
                if isinstance(joined, (int, float)) and joined > 0:
                    # MAX reports milliseconds.
                    return int(joined / 1000) if joined > 10_000_000_000 else int(joined)
                return 0
        return None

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
        try:
            async with self.media_session.get(url, timeout=aiohttp.ClientTimeout(total=60)) as response:
                response.raise_for_status()
                content_length = int(response.headers.get("Content-Length", "0") or 0)
                if content_length > max_bytes:
                    raise ImageDownloadError('too_large')
                data = bytearray()
                async for chunk in response.content.iter_chunked(64 * 1024):
                    data.extend(chunk)
                    if len(data) > max_bytes:
                        raise ImageDownloadError('too_large')
                content_type = response.headers.get("Content-Type", "image/jpeg").split(";", 1)[0]
                return bytes(data), content_type
        except asyncio.TimeoutError:
            raise ImageDownloadError('timeout') from None
        except aiohttp.ClientResponseError as exc:
            raise ImageDownloadError('http_error', status=exc.status) from None
        except aiohttp.ClientError:
            raise ImageDownloadError('network_error') from None
        except ValueError:
            raise ImageDownloadError('invalid_response') from None

    async def upload_image(self, image: bytes, filename: str = "postcard.png") -> str:
        endpoint = await self._request("POST", "/uploads", params={"type": "image"})
        upload_url = endpoint["url"]
        form = aiohttp.FormData()
        content_type = "image/jpeg" if image.startswith(b"\xff\xd8\xff") else "image/png"
        if content_type == "image/jpeg":
            filename = str(Path(filename).with_suffix('.jpg'))
        form.add_field("data", image, filename=filename, content_type=content_type)
        async with self.media_session.post(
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
            async with self.media_session.post(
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
    ) -> str:
        """Download an MP4 temporarily and upload it to MAX with a known length."""
        temp = tempfile.NamedTemporaryFile(
            prefix="maxbot-video-", suffix=".mp4", delete=False
        )
        temp_path = Path(temp.name)
        temp.close()
        try:
            received = 0
            async with self.media_session.get(
                source_url, timeout=aiohttp.ClientTimeout(total=600)
            ) as source:
                source.raise_for_status()
                content_length = int(source.headers.get("Content-Length", "0") or 0)
                if content_length > max_bytes:
                    raise ValueError("Видео превышает лимит MAX в 250 МБ")
                with temp_path.open("wb") as output:
                    async for chunk in source.content.iter_chunked(256 * 1024):
                        received += len(chunk)
                        if received > max_bytes:
                            raise ValueError("Видео превышает лимит MAX в 250 МБ")
                        output.write(chunk)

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
                async with self.media_session.post(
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
        # Open first: a missing local asset must not allocate a remote upload.
        # The context manager also closes it if endpoint creation fails.
        with path.open("rb") as file_handle:
            endpoint = await self._request("POST", "/uploads", params={"type": "video"})
            upload_url = endpoint["url"]
            form = aiohttp.FormData()
            form.add_field(
                "data",
                file_handle,
                filename=path.name,
                content_type="video/mp4",
            )
            async with self.media_session.post(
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
    ) -> dict[str, Any]:
        token = await self.upload_video_from_url(video_url)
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
