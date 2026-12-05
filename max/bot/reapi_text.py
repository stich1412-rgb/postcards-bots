"""GPT-6.1 Sol transport for the bot's existing structured analysis contracts."""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import re
import time
from typing import Any

import aiohttp

from .reapi_rate_limit import ReAPIRequestLimiter

log = logging.getLogger(__name__)


class ReAPITextError(RuntimeError):
    pass


class ReAPIResponsesClient:
    API_URL = "https://reapi.ai/api/v1/chat/completions"

    def __init__(self, api_key, session, image_store, *, model="gpt-6.1-sol",
                 limiter: ReAPIRequestLimiter | None = None, max_retries=3):
        if model != "gpt-6.1-sol":
            raise ValueError("Expected gpt-6.1-sol")
        if not api_key:
            raise ValueError("reAPI analysis authentication is unavailable")
        self._api_key = api_key
        self.session = session
        self.image_store = image_store
        self.model = model
        self.limiter = limiter or ReAPIRequestLimiter()
        self.max_retries = max(0, min(3, max_retries))

    def _image(self, item, urls):
        value = item.get("image_url")
        if not isinstance(value, str):
            raise ReAPITextError("Analysis image is missing")
        match = re.fullmatch(r"data:(image/(?:jpeg|png|webp|gif));base64,(.+)", value, re.S)
        if match is None:
            raise ReAPITextError("Expected an inline analysis image")
        if len(match[2]) > 28_000_000:
            raise ReAPITextError("Analysis image is too large")
        try:
            image = base64.b64decode(match[2], validate=True)
        except (ValueError, binascii.Error):
            raise ReAPITextError("Analysis image is invalid") from None
        if not image:
            raise ReAPITextError("Analysis image is empty")
        url = self.image_store.put(image, match[1])
        urls.append(url)
        return {"type": "image_url", "image_url": {
            "url": url, "detail": item.get("detail", "high"),
        }}

    def _request(self, payload, urls):
        fmt = (payload.get("text") or {}).get("format") or {}
        if fmt.get("type") != "json_schema" or not isinstance(fmt.get("schema"), dict):
            raise ReAPITextError("Analysis requires a JSON schema")
        messages = []
        if payload.get("instructions"):
            messages.append({"role": "system", "content": payload["instructions"]})
        source = payload.get("input")
        if isinstance(source, str):
            messages.append({"role": "user", "content": source})
        elif isinstance(source, list):
            for message in source:
                if not isinstance(message, dict) or message.get("role") != "user":
                    raise ReAPITextError("Unsupported analysis message")
                blocks = []
                for item in message.get("content") or []:
                    if not isinstance(item, dict):
                        raise ReAPITextError("Invalid analysis content")
                    if item.get("type") == "input_text" and isinstance(item.get("text"), str):
                        blocks.append({"type": "text", "text": item["text"]})
                    elif item.get("type") == "input_image":
                        blocks.append(self._image(item, urls))
                    else:
                        raise ReAPITextError("Unsupported analysis content")
                if not blocks:
                    raise ReAPITextError("Empty analysis content")
                messages.append({"role": "user", "content": blocks})
        else:
            raise ReAPITextError("Unsupported analysis input")
        if not messages or len(messages) == 1 and messages[0]["role"] == "system":
            raise ReAPITextError("Empty analysis input")
        # Sol's token budget includes reasoning, unlike the old 120-token verdicts.
        return {"model": self.model, "messages": messages, "store": False,
                "stream": False, "reasoning_effort": "low",
                "max_completion_tokens": 4096,
                "response_format": {"type": "json_schema", "json_schema": {
                    "name": fmt.get("name", "analysis"), "strict": True,
                    "schema": fmt["schema"],
                }}}

    @staticmethod
    def _response(body):
        if not isinstance(body, dict) or body.get("error"):
            raise ReAPITextError("reAPI returned an invalid analysis response")
        choices = body.get("choices")
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            raise ReAPITextError("reAPI returned no analysis choice")
        choice = choices[0]
        if choice.get("finish_reason") != "stop":
            raise ReAPITextError("reAPI analysis did not finish completely")
        message = choice.get("message")
        if not isinstance(message, dict) or message.get("refusal") or message.get("tool_calls"):
            raise ReAPITextError("reAPI analysis was refused or unsupported")
        text = message.get("content")
        try:
            result = json.loads(text) if isinstance(text, str) else None
        except ValueError:
            result = None
        if not isinstance(result, dict):
            raise ReAPITextError("reAPI returned invalid structured JSON")
        return {"output": [{"type": "message", "content": [
            {"type": "output_text", "text": text},
        ]}]}

    async def request(self, payload: dict[str, Any]) -> dict[str, Any]:
        urls: list[str] = []
        started = time.monotonic()
        try:
            request = self._request(payload, urls)
            for attempt in range(self.max_retries + 1):
                await self.limiter.acquire()
                try:
                    async with self.session.post(
                        self.API_URL, json=request,
                        headers={"Authorization": "Bearer " + self._api_key,
                                 "Content-Type": "application/json"},
                        timeout=aiohttp.ClientTimeout(total=90), allow_redirects=False,
                    ) as response:
                        if response.status == 429 and attempt < self.max_retries:
                            try:
                                delay = min(30., max(1., float(response.headers.get("Retry-After", 2**attempt))))
                            except (ValueError, TypeError):
                                delay = float(2**attempt)
                            self.limiter.defer(delay)
                            continue
                        if response.status != 200:
                            raise ReAPITextError(f"reAPI analysis HTTP {response.status}")
                        try:
                            body = await response.json(content_type=None)
                        except (ValueError, aiohttp.ClientError):
                            raise ReAPITextError("Invalid reAPI analysis response") from None
                    result = self._response(body)
                    usage = body.get("usage") or {}
                    if not isinstance(usage, dict):
                        usage = {}
                    log.info("reAPI structured completed model=%s elapsed_s=%.2f input_tokens=%s output_tokens=%s",
                             self.model, time.monotonic()-started,
                             usage.get("prompt_tokens"), usage.get("completion_tokens"))
                    return result
                except (aiohttp.ClientError, asyncio.TimeoutError):
                    # A lost POST response may already have been billed. Fail closed;
                    # do not retry ambiguously or fall back to direct OpenAI.
                    raise ReAPITextError("reAPI analysis transport error") from None
            raise ReAPITextError("reAPI analysis retry limit exceeded")
        finally:
            self.image_store.revoke(urls)
