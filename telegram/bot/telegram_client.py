"""Telegram Bot API transport with the interface expected by the postcard service."""
from __future__ import annotations

import asyncio
import logging
import time
import inspect
import tempfile
from .media_download import download_slot, media_session, event as media_download_event
from .silent_video import remove_audio
import hashlib
import html
import json
import re
from contextvars import ContextVar, Token
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote
from ipaddress import IPv4Address

import aiohttp

from .max_client import CallbackMenuEdit, MaxAPIError, MaxDeliveryUncertainError
from .redaction import redact_telegram_tokens


log = logging.getLogger(__name__)


_edit: ContextVar[CallbackMenuEdit | None] = ContextVar("telegram_menu_edit", default=None)
_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)]+|tg://user\?id=\d+)\)")
_BOLD = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)
ALLOWED_UPDATES = ['message', 'callback_query', 'pre_checkout_query', 'chat_join_request']


def _html(text: str) -> str:
    text = html.escape(text)
    text = _LINK.sub(lambda m: f'<a href="{m.group(2)}">{m.group(1)}</a>', text)
    return _BOLD.sub(r"<b>\1</b>", text)


def _keyboard(attachments: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    for attachment in attachments or []:
        if attachment.get("type") != "inline_keyboard":
            continue
        rows = []
        for row in (attachment.get("payload") or {}).get("buttons", []):
            buttons = []
            for button in row:
                if button.get("type") == "callback":
                    buttons.append({"text": button["text"], "callback_data": button["payload"]})
                elif button.get("type") == "link":
                    buttons.append({"text": button["text"], "url": button["url"]})
            if buttons:
                rows.append(buttons)
        return {"inline_keyboard": rows}
    return None


def _mid(chat_id: int, message_id: int) -> str:
    return f"{chat_id}:{message_id}"


def _split_mid(mid: str) -> tuple[int, int]:
    chat_id, message_id = mid.split(":", 1)
    return int(chat_id), int(message_id)


class TelegramClient:
    def __init__(self, token: str, session: aiohttp.ClientSession):
        self.token = token
        self.session = session
        self.base = f"https://api.telegram.org/bot{token}"
        self.files = f"https://api.telegram.org/file/bot{token}"
        self._me: dict[str, Any] | None = None
        self._uploads: dict[str, tuple[bytes | Path, str]] = {}
        self._ui_media_ids: dict[tuple[str, str], str] = {}

    def _source_for_token(self, token: str) -> tuple[bytes | Path | str, str]:
        if token in self._uploads:
            return self._uploads[token]
        # Asset keys survive restarts in the inherited database. Resolve their
        # content hash to the bundled media before treating a token as file_id.
        if re.fullmatch(r"[0-9a-f]{64}", token):
            for path in (Path(__file__).resolve().parent / "assets").rglob("*"):
                if path.is_file() and path.suffix.lower() in {".png", ".jpg", ".mp4"}:
                    if hashlib.sha256(path.read_bytes()).hexdigest() == token:
                        self._uploads[token] = (path, path.name)
                        return self._uploads[token]
        return token, "media"

    async def _call(self, method: str, data: dict[str, Any] | None = None,
                    *, form: aiohttp.FormData | None = None, timeout: int = 60) -> Any:
        # Freeze multipart inputs once. aiohttp consumes FormData when creating
        # a request, even if DNS/TCP connection subsequently fails. Retry only
        # a fresh body and only when connection establishment proves no send.
        fields = []
        if form is not None:
            for options, headers, value in form._fields:
                if hasattr(value, 'read'):
                    position = value.tell()
                    value = await asyncio.to_thread(value.read)
                    # The caller retains ownership of its open file.
                    original = next(v for o, _, v in form._fields if o is options)
                    original.seek(position)
                fields.append((dict(options), dict(headers), value))
        def body():
            if form is None:
                return None
            fresh = aiohttp.FormData()
            for options, headers, value in fields:
                fresh.add_field(options['name'], value,
                                filename=options.get('filename'),
                                content_type=headers.get('Content-Type'))
            return fresh
        started = time.monotonic()
        for attempt in range(3):
            try:
                return await self._call_api(method, data, form=body(), timeout=timeout)
            except (aiohttp.ClientConnectorCertificateError, aiohttp.ClientConnectorSSLError):
                # Never retry or weaken certificate validation.
                log.warning('Telegram transport failure method=%s stage=tls_verification', method)
                raise MaxAPIError(0, 'tls_verification_failed', 'Telegram TLS verification failed') from None
            except (aiohttp.ClientConnectorError, aiohttp.ConnectionTimeoutError) as exc:
                log.warning('Telegram transport failure method=%s stage=before_send error=%s attempt=%s elapsed_ms=%s',
                            method, type(exc).__name__, attempt + 1,
                            round((time.monotonic() - started) * 1000))
                if attempt < 2:
                    await asyncio.sleep(attempt + 1)
                    continue
                raise MaxAPIError(0, 'connect_failed_before_send',
                                  'Telegram connection unavailable before request send') from None
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                log.warning('Telegram transport failure method=%s stage=response_unconfirmed error=%s elapsed_ms=%s',
                            method, type(exc).__name__, round((time.monotonic() - started) * 1000))
                if method.startswith(('send', 'editMessage')):
                    raise MaxDeliveryUncertainError(getattr(exc, 'status', 0) or 0) from None
                raise MaxAPIError(getattr(exc, 'status', 0) or 0,
                                  'transport_error', 'Telegram request failed') from None

    async def _call_api(self, method: str, data: dict[str, Any] | None = None,
                        *, form: aiohttp.FormData | None = None, timeout: int = 60) -> Any:
        for attempt in range(4):
            if method.startswith('send'):
                from .marketing import check_marketing_delivery
                # Multipart retries are disabled, but their first delivery still
                # checks the same consent after all preceding preparation.
                recipient = (data or {}).get('chat_id')
                if recipient is None and form is not None:
                    recipient = next((value for headers, _, value in form._fields
                                      if headers.get('name') == 'chat_id'), None)
                if recipient is not None:
                    await check_marketing_delivery(recipient)
            async with self.session.post(
                f"{self.base}/{method}",
                json={key: value for key, value in data.items() if value is not None}
                if form is None and data is not None else None,
                data=form, timeout=aiohttp.ClientTimeout(total=timeout, connect=15, sock_connect=10),
            ) as response:
                result = await response.json(content_type=None)
                if response.status == 429 and attempt < 3 and form is None:
                    delay = min(int(result.get("parameters", {}).get("retry_after", 1)), 30)
                    await asyncio.sleep(delay)
                    continue
                if not isinstance(result, dict):
                    if method.startswith(('send', 'editMessage')):
                        raise MaxDeliveryUncertainError(response.status)
                    raise MaxAPIError(response.status, 'invalid_response', 'Invalid Telegram response')
                if not result.get("ok"):
                    description = redact_telegram_tokens(str(
                        result.get("description", "Telegram API error")
                    )).replace(self.token, '[REDACTED]')
                    if response.status == 403 and ("blocked" in description.lower()
                                                   or "forbidden" in description.lower()):
                        raise MaxAPIError(403, "chat.denied", "error.dialog.suspended")
                    raise MaxAPIError(response.status, str(result.get("error_code", "telegram")),
                                      description)
                if 'result' not in result:
                    if method.startswith(('send', 'editMessage')):
                        raise MaxDeliveryUncertainError(response.status)
                    raise MaxAPIError(response.status, 'invalid_response', 'Missing Telegram result')
                return result['result']
        raise RuntimeError("Telegram retries exhausted")

    async def me(self) -> dict[str, Any]:
        if self._me is None:
            self._me = await self._call("getMe")
            self._me["user_id"] = self._me["id"]
        return self._me

    async def get_updates(self, marker: int | None) -> dict[str, Any]:
        updates = await self._call("getUpdates", {
            "offset": marker or 0, "limit": 100, "timeout": 30,
            "allowed_updates": ALLOWED_UPDATES,
        }, timeout=40)
        return {"marker": max((u["update_id"] + 1 for u in updates), default=marker),
                "updates": updates}

    async def delete_webhook(self) -> None:
        await self._call("deleteWebhook", {"drop_pending_updates": False})

    async def ensure_webhook(self, url: str, secret: str, *, ip_address: str | None = None) -> None:
        payload = {"url": url, "secret_token": secret,
                   "allowed_updates": ALLOWED_UPDATES, "drop_pending_updates": False}
        if ip_address is not None:
            payload['ip_address'] = str(IPv4Address(ip_address))
        await self._call("setWebhook", payload)

    async def approve_chat_join_request(self, chat_id: int, user_id: int) -> bool:
        try:
            return bool(await self._call('approveChatJoinRequest', {
                'chat_id': chat_id, 'user_id': user_id,
            }))
        except MaxAPIError as exc:
            # A previous request may have succeeded before its response was lost,
            # or another administrator may have approved it in the meantime.
            if exc.status == 400 and await self.channel_membership(chat_id, user_id):
                return True
            raise

    async def answer_callback(self, callback_id: str, notification: str = "",
                              *, user_id: int | None = None) -> None:
        await self._call("answerCallbackQuery", {"callback_query_id": callback_id,
                                                  "text": notification})

    def begin_callback_menu_edit(self, callback_id: str, user_id: int, message_id: str) -> Token:
        return _edit.set(CallbackMenuEdit(callback_id, user_id, message_id, asyncio.current_task()))

    @staticmethod
    def callback_menu_edit_active() -> bool:
        current = _edit.get()
        return bool(current and current.owner is asyncio.current_task())

    @staticmethod
    def callback_menu_edit_used() -> bool:
        current = _edit.get()
        return bool(current and current.used)

    @staticmethod
    def end_callback_menu_edit(token: Token) -> None:
        _edit.reset(token)

    @staticmethod
    def clear_callback_menu_edit() -> None:
        _edit.set(None)

    async def send_message(self, user_id: int, text: str,
                           attachments: list[dict[str, Any]] | None = None,
                           *, disable_link_preview: bool = True) -> dict[str, Any]:
        media = next((a for a in attachments or [] if a.get("type") in {"image", "video", "file"}), None)
        if media:
            token = (media.get("payload") or {}).get("token", "")
            return await self._send_media(user_id, token, text, attachments, media["type"])
        markup = _keyboard(attachments)
        current = _edit.get()
        if current and not current.used and not current.disabled and current.user_id == user_id \
                and current.owner is asyncio.current_task():
            chat_id, message_id = _split_mid(current.message_id)
            # Telegram cannot remove media by editing its caption. A text-only
            # destination must become a new text message instead.
            for edit_method in ('editMessageText',):
                try:
                    payload = {'chat_id': chat_id, 'message_id': message_id,
                               'parse_mode': 'HTML', 'reply_markup': markup}
                    payload['text' if edit_method == 'editMessageText' else 'caption'] = _html(text)
                    if edit_method == 'editMessageText':
                        payload['link_preview_options'] = {'is_disabled': True}
                    elif len(_html(text)) > 1024:
                        break
                    result = await self._call(edit_method, payload)
                except MaxDeliveryUncertainError:
                    raise
                except MaxAPIError as exc:
                    if 'message is not modified' in exc.message.lower():
                        result = {'message_id': message_id}
                    elif exc.status == 400:
                        continue
                    else:
                        raise
                current.used = True
                try:
                    if current.callback_id:
                        await self.answer_callback(current.callback_id, '')
                except MaxAPIError:
                    pass  # The card edit has already succeeded.
                return {'body': {'mid': _mid(chat_id, result['message_id'])}}
            current.disabled = True
        result = await self._call("sendMessage", {"chat_id": user_id, "text": _html(text),
                   "parse_mode": "HTML", "reply_markup": markup,
                   "link_preview_options": {"is_disabled": disable_link_preview}})
        response = {"body": {"mid": _mid(user_id, result["message_id"])}}
        if (current and current.disabled and not current.used
                and current.user_id == user_id and current.owner is asyncio.current_task()):
            # The editor is only opened for an unprotected navigation source or
            # the explicit checkout card. Delete it AFTER the replacement arrived.
            # Never remove the source if sending the next screen was uncertain.
            try:
                await self.delete_message(current.message_id)
            except Exception:
                pass  # Cosmetic cleanup must not replay a delivered reply.
        if (result.get("chat") or {}).get("type") in {"channel", "supergroup"}:
            response["url"] = self.message_url(response["body"]["mid"],
                                               (result.get("chat") or {}).get("username"))
        return response

    async def _send_media(self, user_id: int, token: str, caption: str,
                          attachments: list[dict[str, Any]] | None, kind: str) -> dict[str, Any]:
        source, filename = self._source_for_token(token)
        # Reuse Telegram's confirmed file_id for bundled UI only. Customer
        # outputs remain governed by their existing delivery journals.
        bundled = (isinstance(source, Path) and source.resolve().is_relative_to(
            (Path(__file__).resolve().parent / 'assets').resolve()))
        cache_key = (kind, token) if bundled else None
        if cache_key is not None:
            source = self._ui_media_ids.get(cache_key, source)
        def remember_ui(result):
            if cache_key is None:
                return
            media = result.get('photo') if kind == 'image' else result.get(kind if kind != 'file' else 'document')
            if isinstance(media, list):
                media = media[-1] if media else None
            file_id = media.get('file_id') if isinstance(media, dict) else None
            if isinstance(file_id, str) and file_id:
                self._ui_media_ids[cache_key] = file_id
        field = {"image": "photo", "video": "video", "file": "document"}[kind]
        method = {"image": "sendPhoto", "video": "sendVideo", "file": "sendDocument"}[kind]
        current = _edit.get()
        if (current and not current.used and not current.disabled and current.user_id == user_id
                and current.owner is asyncio.current_task() and len(_html(caption)) <= 1024):
            chat_id, message_id = _split_mid(current.message_id)
            media = {'type': field, 'media': source if isinstance(source, str) else 'attach://upload',
                     'caption': _html(caption), 'parse_mode': 'HTML'}
            payload = {'chat_id': chat_id, 'message_id': message_id,
                       'media': media, 'reply_markup': _keyboard(attachments)}
            try:
                if isinstance(source, (bytes, Path)):
                    form = aiohttp.FormData()
                    for key, value in payload.items():
                        if value is not None:
                            form.add_field(key, json.dumps(value) if isinstance(value, dict) else str(value))
                    content = await asyncio.to_thread(source.read_bytes) if isinstance(source, Path) else source
                    form.add_field('upload', content, filename=filename)
                    result = await self._call('editMessageMedia', form=form, timeout=300)
                else:
                    result = await self._call('editMessageMedia', payload, timeout=300)
            except MaxDeliveryUncertainError:
                raise
            except MaxAPIError as exc:
                if 'message is not modified' in exc.message.lower():
                    result = {'message_id': message_id}
                elif exc.status == 400:
                    current.disabled = True
                    result = None
                else:
                    raise
            if result is not None:
                remember_ui(result)
                current.used = True
                try:
                    if current.callback_id:
                        await self.answer_callback(current.callback_id, '')
                except MaxAPIError:
                    pass
                return {'body': {'mid': _mid(chat_id, result['message_id'])}}
        common = {"chat_id": user_id, "caption": _html(caption), "parse_mode": "HTML",
                  "reply_markup": _keyboard(attachments)}
        separate_text = len(common["caption"]) > 1024
        if separate_text:
            common["caption"] = ""
            common["reply_markup"] = None
        if isinstance(source, bytes) or isinstance(source, Path):
            form = aiohttp.FormData()
            for key, value in common.items():
                if value is not None:
                    form.add_field(key, json.dumps(value) if isinstance(value, dict) else str(value))
            if isinstance(source, Path):
                with source.open("rb") as file:
                    form.add_field(field, file, filename=filename)
                    result = await self._call(method, form=form, timeout=300)
            else:
                form.add_field(field, source, filename=filename)
                result = await self._call(method, form=form, timeout=300)
        else:
            result = await self._call(method, {**common, field: source}, timeout=300)
        remember_ui(result)
        if separate_text:
            try:
                await self.send_message(user_id, caption,
                    [item for item in attachments or [] if item.get('type') == 'inline_keyboard'])
            except Exception:
                # The original media is already delivered. Preserve its success.
                pass
        response = {"body": {"mid": _mid(user_id, result["message_id"])}}
        if (result.get("chat") or {}).get("type") in {"channel", "supergroup"}:
            response["url"] = self.message_url(response["body"]["mid"],
                                               (result.get("chat") or {}).get("username"))
        return response

    async def upload_image(self, image: bytes, filename: str = "postcard.png") -> str:
        token = hashlib.sha256(image).hexdigest()
        assets = Path(__file__).resolve().parent / "assets"
        fixed = next((path for path in (assets / filename, assets / "examples" / filename)
                      if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == token), None)
        self._uploads[token] = (fixed or image, filename)
        return token

    async def send_image(self, user_id: int, image: bytes, caption: str,
                         extra_attachments: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        token = await self.upload_image(image)
        try:
            return await self.send_image_token(user_id, token, caption, extra_attachments)
        finally:
            if isinstance(self._uploads.get(token, (None,))[0], bytes):
                self._uploads.pop(token, None)

    async def send_image_token(self, user_id: int, token: str, caption: str,
                               extra_attachments: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        return await self.send_message(user_id, caption, [{"type": "image", "payload": {"token": token}},
                                                     *(extra_attachments or [])])

    async def send_channel_image_token(
        self, chat_id: int, token: str, caption: str,
        attachments: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        return await self.send_image_token(chat_id, token, caption, attachments)

    @staticmethod
    def message_url(message_id: str, username: str | None = None) -> str | None:
        try:
            chat_id, mid = _split_mid(message_id)
        except (TypeError, ValueError):
            return None
        if username:
            return f"https://t.me/{username}/{mid}"
        if str(chat_id).startswith("-100"):
            return f"https://t.me/c/{str(chat_id)[4:]}/{mid}"
        return None

    async def upload_video_file(self, path: Path) -> str:
        token = f"video:{path.resolve()}"
        self._uploads[token] = (path, path.name)
        return token

    async def upload_video_from_url(self, source_url: str, *, filename: str = "animated-photo.mp4",
                                    max_bytes: int = 50 * 1024 * 1024, silent: bool = False,
                                    before_upload=None) -> str:
        content = None
        for attempt in range(3):
            try:
                async with download_slot('video'):
                    content, _ = await self._download_media(source_url, max_bytes=max_bytes, timeout=90, result_media=True)
                media_download_event('success', 'video')
                break
            except MaxAPIError as exc:
                if not (exc.status == 0 or exc.status == 429 or exc.status >= 500) or attempt == 2:
                    media_download_event('failure', 'video')
                    raise
                media_download_event('retry', 'video')
                await asyncio.sleep(attempt + 1)
        if silent:
            with tempfile.TemporaryDirectory(prefix='tg-silent-') as folder:
                path = Path(folder) / 'result.mp4'
                await asyncio.to_thread(path.write_bytes, content)
                await remove_audio(path)
                content = await asyncio.to_thread(path.read_bytes)
        if before_upload is not None:
            await before_upload(content)
        token = hashlib.sha256(content).hexdigest()
        self._uploads[token] = (content, filename)
        return token

    async def send_video_token(self, user_id: int, token: str, caption: str,
                               extra_attachments: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        return await self.send_message(user_id, caption, [{"type": "video", "payload": {"token": token}},
                                                     *(extra_attachments or [])])

    async def send_video_url(self, user_id: int, video_url: str, caption: str,
                             extra_attachments: list[dict[str, Any]] | None = None, *,
                             silent: bool = False,
                             before_send: Callable[[], None] | None = None,
                             before_upload: Callable[[bytes], Awaitable[None]] | None = None) -> dict[str, Any]:
        token = await self.upload_video_from_url(video_url, silent=silent, before_upload=before_upload)
        try:
            if before_send is not None:
                prepared = before_send()
                if inspect.isawaitable(prepared):
                    await prepared
            return await self.send_video_token(user_id, token, caption, extra_attachments)
        finally:
            self._uploads.pop(token, None)

    async def send_file(self, user_id: int, path: Path, caption: str,
                        *, content_type: str | None = None) -> None:
        token = f"file:{path.resolve()}"
        self._uploads[token] = (path, path.name)
        await self.send_message(user_id, caption, [{"type": "file", "payload": {"token": token}}])

    async def download_image(self, url: str, max_bytes: int = 20 * 1024 * 1024) -> tuple[bytes, str]:
        # File lookup and download are read-only. Retrying them cannot send a
        # duplicate result or submit another paid image generation.
        for attempt in range(3):
            try:
                return await self._download_image_once(url, max_bytes)
            except MaxAPIError as exc:
                if isinstance(exc, MaxDeliveryUncertainError):
                    raise
                transient = (
                    exc.status == 0 and exc.code in {'transport_error', 'download_failed'}
                ) or exc.status in {429, 500, 502, 503, 504}
                if not transient or attempt == 2:
                    raise
                await asyncio.sleep(attempt + 1)
        raise AssertionError("Unreachable image download retry state")

    async def _download_image_once(self, url: str, max_bytes: int) -> tuple[bytes, str]:
        if url.startswith("telegram-file:"):
            file_id = url.removeprefix("telegram-file:")
            details = await self._call("getFile", {"file_id": file_id})
            file_path = details["file_path"]
            url = f"{self.files}/{quote(file_path, safe='/')}"
        content, content_type = await self._download_media(url, max_bytes=max_bytes, timeout=60)
        if content_type == "application/octet-stream":
            content_type = "image/png" if url.lower().endswith(".png") else "image/jpeg"
        return content, content_type

    async def _download_media(self, url: str, *, max_bytes: int, timeout: int, result_media: bool = False) -> tuple[bytes, str]:
        try:
            async with (media_session(self.session) if result_media else self.session).get(url, timeout=aiohttp.ClientTimeout(total=timeout)) as response:
                if response.status != 200:
                    raise MaxAPIError(response.status, 'download_failed', 'Media download failed')
                content = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    content.extend(chunk)
                    if len(content) > max_bytes:
                        raise ValueError('Медиафайл превышает допустимый размер')
                content_type = response.headers.get('Content-Type', 'image/jpeg').split(';', 1)[0]
                return bytes(content), content_type
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            # ClientResponseError includes the full URL, including Telegram's token.
            raise MaxAPIError(getattr(exc, 'status', 0) or 0,
                              'download_failed', 'Media download failed') from None

    async def channel_membership(self, chat_id: int, user_id: int) -> bool:
        """Verify membership strictly; let callers distinguish API outages."""
        member = await self._call('getChatMember', {'chat_id': chat_id, 'user_id': user_id})
        return member.get('status') in {'creator', 'administrator', 'member'} or (
            member.get('status') == 'restricted' and member.get('is_member') is True
        )

    async def is_channel_member(self, chat_id: int, user_id: int) -> bool:
        try:
            return await self.channel_membership(chat_id, user_id)
        except MaxAPIError:
            return False

    async def channel_members(self, chat_id: int, user_ids: list[int]) -> set[int]:
        return {user_id for user_id in user_ids if await self.is_channel_member(chat_id, user_id)}

    async def delete_message(self, message_id: str) -> bool:
        chat_id, mid = _split_mid(message_id)
        return bool(await self._call("deleteMessage", {"chat_id": chat_id, "message_id": mid}))

    async def edit_message(self, message_id: str, text: str,
                           attachments: list[dict[str, Any]]) -> bool:
        chat_id, mid = _split_mid(message_id)
        await self._call("editMessageText", {"chat_id": chat_id, "message_id": mid,
                                           "text": _html(text), "parse_mode": "HTML",
                                           "reply_markup": _keyboard(attachments)})
        return True


def normalize_update(update: dict[str, Any]) -> dict[str, Any] | None:
    """Map Telegram messages to the existing MAX-shaped business event."""
    if request := update.get('chat_join_request'):
        sender = request.get('from') or {}
        chat = request.get('chat') or {}
        if chat.get('type') != 'channel' or not sender.get('id') or sender.get('is_bot'):
            return None
        return {
            'update_type': 'telegram_chat_join_request',
            'telegram_update_id': update['update_id'],
            'chat_id': chat['id'],
            'user': {'user_id': sender['id']},
            'invite_link': (request.get('invite_link') or {}).get('invite_link'),
        }
    if message := update.get("message"):
        sender = message.get("from") or {}
        if message.get("chat", {}).get("type") != "private":
            return None
        attachments = []
        if message.get("photo"):
            attachments.append({"type": "image", "payload": {
                "url": "telegram-file:" + message["photo"][-1]["file_id"]}})
        elif (document := message.get("document")) and document.get("mime_type", "").startswith("image/"):
            attachments.append({"type": "file" if document.get("mime_type") in {"image/png", "image/jpeg"} else "image", "filename": document.get("file_name", "photo.jpg" if document.get("mime_type") == "image/jpeg" else "photo.png"), "payload": {"url": "telegram-file:" + document["file_id"]}})
        return {"update_type": "message_created", "telegram_update_id": update["update_id"],
                "message": {"timestamp": int(message["date"]) * 1000 if message.get("date") else None,
                            "sender": {"user_id": sender.get("id"),
                                        "first_name": sender.get("first_name"),
                                        "username": sender.get("username"),
                                        "is_bot": sender.get("is_bot", False)},
                            "body": {"mid": _mid(message["chat"]["id"], message["message_id"]),
                                     "text": message.get("text") or message.get("caption") or "",
                                     "attachments": attachments}}}
    if callback := update.get("callback_query"):
        message = callback.get("message") or {}
        sender = callback.get("from") or {}
        if message.get("chat", {}).get("type") != "private":
            return None
        return {"update_type": "message_callback", "telegram_update_id": update["update_id"],
                "callback": {"callback_id": callback["id"], "payload": callback.get("data", ""),
                             "user": {"user_id": sender.get("id"),
                                      "first_name": sender.get("first_name"),
                                      "username": sender.get("username")}},
                "message": {"body": {"mid": _mid(message["chat"]["id"], message["message_id"]),
                                     "text": message.get("text") or message.get("caption") or "",
                                     "attachments": []}}}
    return None
