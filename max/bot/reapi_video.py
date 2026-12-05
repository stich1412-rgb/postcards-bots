from __future__ import annotations

import asyncio
import logging
import random
import time
from dataclasses import dataclass
from typing import Any

import aiohttp

from .country_restrictions import apply_country_restriction
from .reapi_rate_limit import ReAPIRequestLimiter


log = logging.getLogger(__name__)


class ReAPIError(RuntimeError):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"reAPI {status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class ReAPIVideoResult:
    task_id: str
    video_url: str
    credits: int | None


class ReAPIVideoClient:
    BASE_URL = "https://reapi.ai/api/v1"

    def __init__(
        self,
        api_key: str,
        session: aiohttp.ClientSession,
        *,
        model: str = "grok-imagine-1.0-video",
        resolution: str = "480p",
        aspect_ratio: str = "9:16",
        max_retries: int = 5,
        poll_seconds: float = 5.0,
        max_wait_seconds: int = 60 * 60,
        limiter: ReAPIRequestLimiter | None = None,
    ):
        self.api_key = api_key
        self.session = session
        self.model = model
        self.resolution = resolution
        self.aspect_ratio = aspect_ratio
        self.max_retries = max(0, max_retries)
        self.poll_seconds = max(2.0, poll_seconds)
        self.max_wait_seconds = max(60, max_wait_seconds)
        self.limiter = limiter or ReAPIRequestLimiter()

    @property
    def headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    @staticmethod
    def default_prompt(audio: bool, user_prompt: str | None = None) -> str:
        request = (user_prompt or "").strip()[:300]
        sound = (
            "The clip must be completely silent. No audio, music, speech, sighs, "
            "inhalations, exhalations, breathing sounds or other vocalizations. "
            "Ignore any sound, dialogue, or music request in the description. "
            "No visible sighing, exaggerated inhaling or exhaling movements."
        )
        base = (
            "Animate this photograph into a realistic cinematic portrait. Identity lock: the face "
            "must remain the exact same person in every frame. Preserve facial geometry, eyes, "
            "nose, mouth, skin tone, apparent age, distinguishing features, clothing, background, "
            "and composition. Never perform a face swap or replace the person. Add natural "
            "blinking. Avoid face warping, new people, extra limbs, sudden "
            "motion, scene changes, captions, logos, and text. Keep motion physically plausible "
            "and prioritize identity preservation over the user's request. "
        )
        if request:
            base += f"User's requested action and scene direction: {request}\n"
        else:
            base += (
                "Use a slight warm smile, subtle head movement, delicate hair and fabric motion, "
                "and a very slow smooth camera push-in. "
            )
        return apply_country_restriction(base + sound)

    async def balance(self) -> int:
        payload = await self._request_json("GET", "/balance", retry_network=True)
        return int(payload["balance"])

    async def submit(
        self,
        image_url: str,
        *,
        duration: int,
        audio: bool,
        resolution: str | None = None,
        user_prompt: str | None = None,
    ) -> str:
        if duration not in {6, 10}:
            raise ValueError("Supported video durations are 6 and 10 seconds")
        selected_resolution = resolution or self.resolution
        if selected_resolution not in {"480p", "720p"}:
            raise ValueError("Supported video resolutions are 480p and 720p")
        request = {
            "model": self.model,
            "prompt": self.default_prompt(audio, user_prompt),
            "image_urls": [image_url],
            "duration": duration,
        }
        if self.model == "grok-imagine-1.0-video":
            request.update(quality=selected_resolution, size=self.aspect_ratio)
        else:
            # Compatibility for existing callers configured with the older model.
            request.update(resolution=selected_resolution,
                           aspect_ratio=self.aspect_ratio, audio=audio)
        payload = await self._request_json(
            "POST", "/videos/generations", json=request, retry_network=False,
        )
        task_id = payload.get("id") or payload.get("task_id")
        if not isinstance(task_id, str) or not task_id:
            raise ReAPIError(200, "invalid_response", "Task id is missing")
        return task_id

    async def wait(self, task_id: str) -> ReAPIVideoResult:
        deadline = time.monotonic() + self.max_wait_seconds
        while True:
            payload = await self._request_json(
                "GET", f"/tasks/{task_id}", retry_network=True
            )
            status = str(payload.get("status") or "").lower()
            if status == "completed":
                output = payload.get("output") or {}
                urls = output.get("video_urls") or []
                if not urls or not isinstance(urls[0], str):
                    raise ReAPIError(200, "invalid_response", "Completed task has no video URL")
                usage = payload.get("usage") or {}
                credits_raw = usage.get("credits")
                return ReAPIVideoResult(
                    task_id=task_id,
                    video_url=urls[0],
                    credits=int(credits_raw) if credits_raw is not None else None,
                )
            if status == "failed":
                error = payload.get("error") or {}
                raise ReAPIError(
                    200,
                    str(error.get("code") or "task_failed"),
                    str(error.get("message") or "Video generation failed"),
                )
            if time.monotonic() >= deadline:
                raise ReAPIError(504, "poll_timeout", "Video generation exceeded one hour")
            await asyncio.sleep(self.poll_seconds)

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        retry_network: bool,
    ) -> dict[str, Any]:
        for attempt in range(self.max_retries + 1):
            try:
                await self.limiter.acquire()
                async with self.session.request(
                    method,
                    self.BASE_URL + path,
                    headers=self.headers,
                    json=json,
                    timeout=aiohttp.ClientTimeout(total=45),
                ) as response:
                    try:
                        payload = await response.json(content_type=None)
                    except Exception:
                        payload = {"error": {"message": (await response.text())[:500]}}
                    if response.status < 400:
                        if not isinstance(payload, dict):
                            raise ReAPIError(response.status, "invalid_response", "JSON object expected")
                        return payload

                    error = payload.get("error") if isinstance(payload, dict) else None
                    code = str(error.get("code") if isinstance(error, dict) else "unknown")
                    message = str(
                        error.get("message") if isinstance(error, dict)
                        else "Unknown reAPI error"
                    )
                    # A gateway may fail after accepting a billable POST. Only
                    # an explicit rate-limit rejection is safe to resubmit;
                    # status polling remains retryable on transient 5xx.
                    retryable = response.status == 429 or (
                        method.upper() == "GET"
                        and response.status in {500, 502, 503, 504}
                    )
                    if not retryable or attempt >= self.max_retries:
                        raise ReAPIError(response.status, code, message)
                    retry_after = response.headers.get("Retry-After")
                    try:
                        delay = float(retry_after) if retry_after else 2 ** attempt
                    except ValueError:
                        delay = 2 ** attempt
                    if response.status == 429:
                        self.limiter.defer(min(30.0, max(1.0, delay)))
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                if not retry_network or attempt >= self.max_retries:
                    raise ReAPIError(0, "network_error", str(exc)) from exc
                delay = 2 ** attempt

            delay = min(30.0, max(1.0, delay)) + random.random() * 0.5
            log.warning(
                "Retrying reAPI %s %s in %.1fs (attempt %s/%s)",
                method,
                path,
                delay,
                attempt + 1,
                self.max_retries,
            )
            await asyncio.sleep(delay)

        raise ReAPIError(500, "retry_exhausted", "reAPI retry loop exhausted")
