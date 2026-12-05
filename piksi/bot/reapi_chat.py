"""GPT-6.1 Sol adapter for the bot's structured text and vision requests."""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import time
from typing import Any

import aiohttp

from .safety_audit import audit_event


log = logging.getLogger(__name__)
REAPI_REASONING_MODEL = 'gpt-6.1-sol'


class ReAPIChatError(RuntimeError):
    """Technical failure only; never include provider bodies or image URLs."""


class ReAPIResponsesClient:
    API_URL = 'https://reapi.ai/api/v1/chat/completions'
    MAX_IMAGE_BYTES = 30 * 1024 * 1024

    def __init__(self, api_key: str, session: aiohttp.ClientSession, *, media: Any):
        self.api_key = api_key
        self.session = session
        self.media = media

    def _chat_payload(self, payload: dict, paths: list) -> dict:
        if payload.get('model') != REAPI_REASONING_MODEL:
            raise ReAPIChatError('Unsupported reAPI reasoning model')
        messages = []
        if instructions := payload.get('instructions'):
            messages.append({'role': 'developer', 'content': instructions})
        inputs = payload['input']
        if isinstance(inputs, str):
            inputs = [{'role': 'user', 'content': [{'type': 'input_text', 'text': inputs}]}]
        for message in inputs:
            content = []
            for part in message['content']:
                if part['type'] == 'input_text':
                    content.append({'type': 'text', 'text': part['text']})
                elif part['type'] == 'input_image':
                    url = part['image_url']
                    if not isinstance(url, str) or not url.startswith('data:image/'):
                        raise ReAPIChatError('Expected an inline reference image')
                    header, separator, encoded = url.partition(',')
                    if (not separator or not header.endswith(';base64')
                            or len(encoded) > (self.MAX_IMAGE_BYTES + 2) // 3 * 4):
                        raise ReAPIChatError('Invalid inline reference image')
                    try:
                        data = base64.b64decode(encoded, validate=True)
                    except (ValueError, binascii.Error):
                        raise ReAPIChatError('Invalid inline reference image') from None
                    if not data or len(data) > self.MAX_IMAGE_BYTES:
                        raise ReAPIChatError('Invalid reference image size')
                    media_type = header[5:].split(';', 1)[0]
                    public_url, path = self.media.put(data, media_type)
                    paths.append(path)
                    content.append({'type': 'image_url', 'image_url': {
                        'url': public_url, 'detail': part.get('detail', 'high'),
                    }})
                else:
                    raise ReAPIChatError('Unsupported reasoning input part')
            messages.append({'role': message['role'], 'content': content})
        fmt = payload['text']['format']
        if fmt.get('type') != 'json_schema' or fmt.get('strict') is not True:
            raise ReAPIChatError('A strict output schema is required')
        return {
            'model': REAPI_REASONING_MODEL, 'messages': messages,
            'response_format': {'type': 'json_schema', 'json_schema': {
                'name': fmt['name'], 'strict': True, 'schema': fmt['schema'],
            }},
            'reasoning_effort': 'low',
            # The cap includes reasoning tokens as well as the visible JSON.
            'max_completion_tokens': max(3072, int(payload.get('max_output_tokens', 800)) + 2048),
            'store': False,
        }

    async def request(self, payload: dict) -> dict:
        paths = []
        started = time.monotonic()
        try:
            chat = self._chat_payload(payload, paths)
            for attempt in range(3):
                async with self.session.post(
                    self.API_URL, json=chat,
                    headers={'Authorization': 'Bearer ' + self.api_key},
                    timeout=aiohttp.ClientTimeout(total=90),
                ) as response:
                    if response.status == 429 and attempt < 2:
                        # A definite rate-limit rejection can be retried. Lost
                        # responses and 5xx outcomes must not duplicate billing.
                        try:
                            delay = float(response.headers.get('Retry-After', 2 ** attempt))
                        except (ValueError, TypeError):
                            delay = 2 ** attempt
                        await response.read()
                    elif response.status >= 400:
                        raise ReAPIChatError(f'reAPI chat HTTP {response.status}')
                    else:
                        try:
                            body = await response.json(content_type=None)
                        except (ValueError, TypeError):
                            raise ReAPIChatError('Invalid reAPI chat response') from None
                        break
                await asyncio.sleep(min(10, max(.5, delay)))
            else:
                raise ReAPIChatError('reAPI chat rate limit exhausted')
            if not isinstance(body, dict):
                raise ReAPIChatError('Invalid reAPI chat response')
            choices = body.get('choices')
            if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
                raise ReAPIChatError('Invalid reAPI chat choices')
            choice = choices[0]
            message = choice.get('message') or {}
            if not isinstance(message, dict):
                raise ReAPIChatError('Invalid reAPI chat message')
            text = message.get('content')
            if (choice.get('finish_reason') != 'stop' or message.get('refusal')
                    or not isinstance(text, str) or not text.strip()):
                raise ReAPIChatError('Incomplete or refused reAPI reasoning result')
            try:
                decoded = json.loads(text)
            except ValueError:
                raise ReAPIChatError('Invalid reAPI reasoning JSON') from None
            if not isinstance(decoded, dict):
                raise ReAPIChatError('Invalid reAPI reasoning object')
            await audit_event('reasoning_completed', model=REAPI_REASONING_MODEL)
            log.info('reAPI reasoning completed: model=%s duration_ms=%s',
                     REAPI_REASONING_MODEL, round((time.monotonic() - started) * 1000))
            return {'output': [{'type': 'message', 'content': [
                {'type': 'output_text', 'text': text},
            ]}]}
        except (aiohttp.ClientError, asyncio.TimeoutError):
            raise ReAPIChatError('reAPI reasoning network error') from None
        finally:
            for path in paths:
                path.unlink(missing_ok=True)
