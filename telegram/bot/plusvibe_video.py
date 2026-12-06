"""Photo animation through PlusVibeAPI (grok-imagine-video:pixel).

The client keeps the interface of ReAPIVideoClient, so the service does not
care which provider animates the photo. Task ids are stored with a ``pv-``
prefix; an id without it belongs to a reAPI job and is polled there.

reAPI stays as the reserve. When PlusVibe does not accept a job, or accepts it
and then reports a failure, the same request is sent to reAPI once.
"""
from __future__ import annotations

import asyncio
import logging
import os
import random
import re
import time
from pathlib import Path
from typing import Any

import aiohttp

from .reapi_video import ReAPIError, ReAPIVideoClient, ReAPIVideoResult


log = logging.getLogger(__name__)

# The stored id must satisfy the journal's [A-Za-z0-9_-]{1,160} rule.
TASK_PREFIX = "pv-"
_JOB_ID = re.compile(r"[A-Za-z0-9_-]{1,150}\Z")
REMEMBERED_REQUESTS = 2000
FAILED_STATUSES = frozenset({"fail", "failed", "error", "canceled", "cancelled"})


class PlusVibeError(ReAPIError):
    """Same status/code contract as ReAPIError, so existing handling applies."""

    def __init__(self, status: int, code: str, message: str):
        RuntimeError.__init__(self, f"PlusVibe {status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message


class PlusVibeVideoClient:
    BASE_URL = "https://plusvibeapi.ru"

    def __init__(
        self,
        api_key: str,
        session: aiohttp.ClientSession,
        *,
        legacy: ReAPIVideoClient | None = None,
        model: str = "grok-imagine-video:pixel",
        version: str = "1.5",
        resolution: str = "480p",
        aspect_ratio: str = "9:16",
        max_retries: int = 5,
        poll_seconds: float = 5.0,
        max_wait_seconds: int = 60 * 60,
    ):
        self.api_key = api_key
        self.session = session
        self.legacy = legacy
        self.model = model
        self.version = version
        self.resolution = resolution
        self.aspect_ratio = aspect_ratio
        self.max_retries = max(0, max_retries)
        self.poll_seconds = max(2.0, poll_seconds)
        self.max_wait_seconds = max(60, max_wait_seconds)
        # Requests of accepted jobs, kept in memory so that a job PlusVibe fails
        # can be repeated through the reserve. Lost on restart by design: a job
        # recovered after a restart is simply reported as failed and refunded.
        self._requests: dict[str, dict[str, Any]] = {}

    @classmethod
    def configured(
        cls,
        session: aiohttp.ClientSession,
        legacy: ReAPIVideoClient | None,
        *,
        resolution: str = "480p",
        aspect_ratio: str = "9:16",
        max_retries: int = 5,
    ) -> "PlusVibeVideoClient | ReAPIVideoClient | None":
        """Return the PlusVibe client when VIDEO_PROVIDER=plusvibe, else ``legacy``."""
        if os.getenv("VIDEO_PROVIDER", "reapi").strip().lower() != "plusvibe":
            return legacy
        key = os.getenv("PLUSVIBE_API_KEY", "").strip()
        if not key:
            path = Path(os.getenv("PLUSVIBE_API_KEY_FILE", "/run/secrets/plusvibe-video.key"))
            try:
                key = path.read_text().strip()
            except OSError:
                key = ""
        if not key:
            log.error("VIDEO_PROVIDER=plusvibe but no PlusVibe key is available; using reAPI")
            return legacy
        return cls(
            key,
            session,
            legacy=legacy,
            model=os.getenv("PLUSVIBE_VIDEO_MODEL", "grok-imagine-video:pixel").strip(),
            version=os.getenv("PLUSVIBE_VIDEO_VERSION", "1.5").strip(),
            resolution=resolution,
            aspect_ratio=aspect_ratio,
            max_retries=max_retries,
        )

    @property
    def headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    default_prompt = staticmethod(ReAPIVideoClient.default_prompt)

    async def balance(self) -> float:
        payload = await self._request_json("GET", "/v1/balance", retry_network=True)
        return float(payload["balance"])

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
        arguments = {
            "duration": duration, "audio": audio,
            "resolution": resolution, "user_prompt": user_prompt,
        }
        try:
            job_id = await self._submit(
                image_url, duration, audio, selected_resolution, user_prompt
            )
        except PlusVibeError as exc:
            if self.legacy is None:
                raise
            # The job may have been accepted when the answer was lost. An unused
            # PlusVibe job is cheaper than leaving the user without a video.
            log.warning(
                "PlusVibe did not accept the job (%s %s); using the reAPI reserve",
                exc.status, exc.code,
            )
            return await self.legacy.submit(image_url, **arguments)
        self._requests[job_id] = {"image_url": image_url, **arguments}
        while len(self._requests) > REMEMBERED_REQUESTS:
            self._requests.pop(next(iter(self._requests)))
        return TASK_PREFIX + job_id

    async def _submit(
        self,
        image_url: str,
        duration: int,
        audio: bool,
        selected_resolution: str,
        user_prompt: str | None,
    ) -> str:
        request = {
            "model": self.model,
            "prompt": self.default_prompt(audio, user_prompt),
            "opts": {
                "version": self.version,
                "input": "image-to-video",
                "resolution": selected_resolution,
                "duration": str(duration),
                "aspect_ratio": self.aspect_ratio,
                "image_url": image_url,
            },
        }
        payload = await self._request_json(
            "POST", "/api/media/generate", json=request, retry_network=False,
        )
        job_id = payload.get("jobId")
        if (payload.get("ok") is False or not isinstance(job_id, str)
                or not _JOB_ID.fullmatch(job_id)):
            raise PlusVibeError(
                200,
                str(payload.get("errorCode") or payload.get("error") or "invalid_response"),
                str(payload.get("message") or payload.get("failMsg") or "Job id is missing")[:300],
            )
        return job_id

    async def wait(self, task_id: str) -> ReAPIVideoResult:
        if not task_id.startswith(TASK_PREFIX):
            if self.legacy is None:
                raise PlusVibeError(0, "unknown_task", "Task belongs to another provider")
            return await self.legacy.wait(task_id)
        job_id = task_id[len(TASK_PREFIX):]
        deadline = time.monotonic() + self.max_wait_seconds
        while True:
            payload = await self._request_json(
                "GET", f"/api/media/jobs/{job_id}", retry_network=True
            )
            status = str(payload.get("status") or "").lower()
            if status == "success":
                urls = payload.get("resultUrls") or []
                if not urls or not isinstance(urls[0], str) or not urls[0]:
                    raise PlusVibeError(200, "invalid_response", "Completed job has no video URL")
                url = urls[0] if urls[0].startswith("http") else self.BASE_URL + urls[0]
                log.info(
                    "PlusVibe video completed job=%s model=%s price_rub=%s",
                    job_id, payload.get("effectiveModel") or self.model, payload.get("priceRub"),
                )
                self._requests.pop(job_id, None)
                return ReAPIVideoResult(task_id=task_id, video_url=url, credits=None)
            if status in FAILED_STATUSES:
                code = str(
                    payload.get("errorCode") or payload.get("failReason") or "task_failed"
                )
                message = str(
                    payload.get("failReasonMessage") or payload.get("failMsg")
                    or "Video generation failed"
                )[:300]
                remembered = self._requests.pop(job_id, None)
                if self.legacy is not None and remembered is not None:
                    log.warning(
                        "PlusVibe job %s failed (%s); repeating through the reAPI reserve",
                        job_id, code,
                    )
                    image_url = remembered.pop("image_url")
                    reserve_id = await self.legacy.submit(image_url, **remembered)
                    return await self.legacy.wait(reserve_id)
                raise PlusVibeError(200, code, message)
            if time.monotonic() >= deadline:
                raise PlusVibeError(504, "poll_timeout", "Video generation exceeded one hour")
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
                        payload = {"error": (await response.text())[:300]}
                    if response.status < 400:
                        if not isinstance(payload, dict):
                            raise PlusVibeError(
                                response.status, "invalid_response", "JSON object expected"
                            )
                        return payload
                    body = payload if isinstance(payload, dict) else {}
                    error = body.get("error")
                    code = str(
                        body.get("errorCode")
                        or (error.get("code") if isinstance(error, dict) else error)
                        or "unknown"
                    )[:80]
                    message = str(
                        body.get("message")
                        or (error.get("message") if isinstance(error, dict) else "")
                        or "Unknown PlusVibe error"
                    )[:300]
                    # A gateway may fail after accepting a billable POST. Only an
                    # explicit rate-limit rejection is safe to resubmit; status
                    # polling stays retryable on transient 5xx.
                    retryable = response.status == 429 or (
                        method.upper() == "GET"
                        and response.status in {500, 502, 503, 504}
                    )
                    if not retryable or attempt >= self.max_retries:
                        raise PlusVibeError(response.status, code, message)
                    retry_after = response.headers.get("Retry-After")
                    try:
                        delay = float(retry_after) if retry_after else 2 ** attempt
                    except ValueError:
                        delay = 2 ** attempt
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                if not retry_network or attempt >= self.max_retries:
                    raise PlusVibeError(0, "network_error", str(exc)) from exc
                delay = 2 ** attempt

            delay = min(30.0, max(1.0, delay)) + random.random() * 0.5
            log.warning(
                "Retrying PlusVibe %s %s in %.1fs (attempt %s/%s)",
                method, path, delay, attempt + 1, self.max_retries,
            )
            await asyncio.sleep(delay)

        raise PlusVibeError(500, "retry_exhausted", "PlusVibe retry loop exhausted")
