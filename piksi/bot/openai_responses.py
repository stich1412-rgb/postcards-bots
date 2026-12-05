"""Direct OpenAI transport for Piksi's structured text and vision checks."""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import time

import aiohttp
from .openai_endpoint import openai_endpoint
from .luna_route import response_route

from .safety_audit import audit_event

log = logging.getLogger(__name__)
REASONING_MODEL = 'gpt-6-luna'
# Second-opinion model for safety reviews; routed to Timeweb like Luna.
REVIEW_MODEL = 'gpt-6.1-sol'


class OpenAIResponsesError(RuntimeError):
    """Safe error without provider bodies, customer inputs or reference URLs."""


class OpenAIResponsesClient:
    API_URL = openai_endpoint('responses')
    MAX_IMAGE_BYTES = 30 * 1024 * 1024

    def __init__(self, api_key: str, session: aiohttp.ClientSession):
        self.api_key = api_key
        self.session = session

    def _payload(self, payload: dict) -> dict:
        if payload.get('model') not in (REASONING_MODEL, REVIEW_MODEL):
            raise OpenAIResponsesError('Unsupported OpenAI reasoning model')
        fmt = (payload.get('text') or {}).get('format') or {}
        if fmt.get('type') != 'json_schema' or fmt.get('strict') is not True:
            raise OpenAIResponsesError('A strict output schema is required')
        inputs = payload.get('input')
        if not isinstance(inputs, (str, list)):
            raise OpenAIResponsesError('Invalid reasoning input')
        if isinstance(inputs, list):
            for message in inputs:
                if not isinstance(message, dict) or not isinstance(message.get('content'), list):
                    raise OpenAIResponsesError('Invalid reasoning message')
                for part in message['content']:
                    if not isinstance(part, dict):
                        raise OpenAIResponsesError('Invalid reasoning input part')
                    if part.get('type') == 'input_text':
                        if not isinstance(part.get('text'), str):
                            raise OpenAIResponsesError('Invalid reasoning text')
                    elif part.get('type') == 'input_image':
                        url = part.get('image_url')
                        if not isinstance(url, str) or not url.startswith('data:image/'):
                            raise OpenAIResponsesError('Expected an inline reference image')
                        header, sep, encoded = url.partition(',')
                        if (not sep or not header.endswith(';base64') or
                                len(encoded) > (self.MAX_IMAGE_BYTES + 2) // 3 * 4):
                            raise OpenAIResponsesError('Invalid inline reference image')
                        try:
                            data = base64.b64decode(encoded, validate=True)
                        except (ValueError, binascii.Error):
                            raise OpenAIResponsesError('Invalid inline reference image') from None
                        if not data or len(data) > self.MAX_IMAGE_BYTES:
                            raise OpenAIResponsesError('Invalid reference image size')
                    else:
                        raise OpenAIResponsesError('Unsupported reasoning input part')
        return {
            'model': payload['model'],
            'instructions': payload.get('instructions', ''),
            'input': inputs,
            'text': payload['text'],
            'reasoning': {'effort': 'low'},
            'max_output_tokens': max(3072, int(payload.get('max_output_tokens', 800)) + 2048),
            'store': False,
        }

    async def request(self, payload: dict) -> dict:
        body = self._payload(payload)
        model = body['model']
        endpoint, headers, wire_body, provider = response_route(
            body, self.api_key, safety_review=model == REVIEW_MODEL)
        started = time.monotonic()
        try:
            for attempt in range(3):
                async with self.session.post(
                    endpoint, json=wire_body,
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=90),
                ) as response:
                    if response.status == 429 and attempt < 2:
                        try:
                            delay = float(response.headers.get('Retry-After', 2 ** attempt))
                        except (ValueError, TypeError):
                            delay = 2 ** attempt
                        await response.read()
                    elif response.status >= 400:
                        raise OpenAIResponsesError(f'OpenAI Responses HTTP {response.status}')
                    else:
                        try:
                            result = await response.json(content_type=None)
                        except (ValueError, TypeError):
                            raise OpenAIResponsesError('Invalid OpenAI Responses result') from None
                        break
                # Only definite rate-limit rejections retry; uncertain requests
                # and server errors must not silently duplicate billed work.
                await asyncio.sleep(min(10, max(.5, delay)))
            else:
                raise OpenAIResponsesError('OpenAI reasoning rate limit exhausted')
            if not isinstance(result, dict) or result.get('status') != 'completed':
                raise OpenAIResponsesError('Incomplete OpenAI reasoning result')
            output = result.get('output')
            if not isinstance(output, list):
                raise OpenAIResponsesError('Invalid OpenAI reasoning output')
            texts = []
            for item in output:
                if not isinstance(item, dict):
                    raise OpenAIResponsesError('Invalid OpenAI reasoning output item')
                if item.get('type') == 'reasoning':
                    continue
                if item.get('type') != 'message' or item.get('status') != 'completed':
                    raise OpenAIResponsesError('Invalid OpenAI reasoning message')
                content = item.get('content')
                if not isinstance(content, list):
                    raise OpenAIResponsesError('Invalid OpenAI reasoning content')
                for part in content:
                    if not isinstance(part, dict) or part.get('type') != 'output_text':
                        raise OpenAIResponsesError('Refused or invalid OpenAI reasoning content')
                    texts.append(part.get('text'))
            if len(texts) != 1 or not isinstance(texts[0], str):
                raise OpenAIResponsesError('Missing OpenAI reasoning text')
            try:
                decoded = json.loads(texts[0])
            except ValueError:
                raise OpenAIResponsesError('Invalid OpenAI reasoning JSON') from None
            if not isinstance(decoded, dict):
                raise OpenAIResponsesError('Invalid OpenAI reasoning object')
            await audit_event('reasoning_completed', model=model)
            log.info('Reasoning completed: provider=%s model=%s duration_ms=%s',
                     provider, model, round((time.monotonic() - started) * 1000))
            return result
        except (aiohttp.ClientError, asyncio.TimeoutError):
            raise OpenAIResponsesError('OpenAI reasoning network error') from None
