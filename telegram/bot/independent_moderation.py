"""Independent source review for a provider refusal; never overrides output review.

The raw source bytes and complete effective prompt are sent only to the existing
OpenAI endpoint. No temporary public URLs, prompts or photos are logged/stored.
A flag, malformed reply or unavailable review must prevent a reserve submission.
"""
from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
import json
import logging
import re
import time

import aiohttp

from .openai_endpoint import openai_endpoint

log = logging.getLogger(__name__)


class IndependentReviewUnavailable(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class IndependentDecision:
    blocked: bool
    categories: tuple[str, ...]


class IndependentSourceReview:
    MODEL = 'omni-moderation-latest'
    MAX_RESPONSE = 1_000_000

    def __init__(self, api_key: str, session: aiohttp.ClientSession):
        if not api_key:
            raise ValueError('Independent OpenAI moderation requires a key')
        self._api_key, self.session = api_key, session
        self._slots = asyncio.Semaphore(4)

    @classmethod
    def _parse(cls, body: dict) -> IndependentDecision:
        if not isinstance(body, dict) or body.get('error'):
            raise IndependentReviewUnavailable('Invalid independent moderation reply')
        model = body.get('model')
        if not isinstance(model, str) or not re.fullmatch(
            r'omni-moderation-(?:latest|\d{4}-\d{2}-\d{2})', model
        ):
            raise IndependentReviewUnavailable('Unexpected independent moderation model')
        results = body.get('results')
        if not isinstance(results, list) or len(results) != 1:
            raise IndependentReviewUnavailable('Incomplete independent moderation reply')
        result = results[0]
        if not isinstance(result, dict) or type(result.get('flagged')) is not bool:
            raise IndependentReviewUnavailable('Invalid independent moderation decision')
        categories = result.get('categories')
        if not isinstance(categories, dict) or not categories or not all(
            isinstance(k, str) and re.fullmatch(r'[a-z][a-z0-9_/-]{0,95}', k)
            and type(v) is bool for k, v in categories.items()
        ):
            raise IndependentReviewUnavailable('Invalid independent moderation categories')
        blocked_categories = tuple(sorted(k for k, v in categories.items() if v))
        return IndependentDecision(result['flagged'] or bool(blocked_categories), blocked_categories)

    async def check(self, images: list[tuple[bytes, str]], prompt: str) -> IndependentDecision:
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 100_000:
            raise IndependentReviewUnavailable('Invalid independent moderation text')
        if len(images) > 9 or sum(len(data) for data, _ in images) > 11_000_000:
            raise IndependentReviewUnavailable('Invalid independent moderation input size')
        if any(not data or mime not in {'image/jpeg', 'image/png', 'image/webp'}
               for data, mime in images):
            raise IndependentReviewUnavailable('Invalid independent moderation image')
        inputs = [{'type': 'text', 'text': prompt}]
        inputs.extend({'type': 'image_url', 'image_url': {
            'url': 'data:' + mime + ';base64,' + base64.b64encode(data).decode('ascii')
        }} for data, mime in images)
        started = time.monotonic()
        try:
            async with self._slots:
                async with self.session.post(
                    openai_endpoint('moderations'),
                    headers={'Authorization': 'Bearer ' + self._api_key,
                             'Host': 'api.openai.com'},
                    json={'model': self.MODEL, 'input': inputs},
                    timeout=aiohttp.ClientTimeout(total=30), allow_redirects=False,
                ) as response:
                    # A failed or rate-limited classifier is never a positive decision.
                    if response.status != 200:
                        raise IndependentReviewUnavailable(
                            f'Independent OpenAI moderation HTTP {response.status}')
                    body = await response.content.read(self.MAX_RESPONSE + 1)
                    if len(body) > self.MAX_RESPONSE:
                        raise IndependentReviewUnavailable('Independent moderation reply too large')
                    decision = self._parse(json.loads(body))
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, UnicodeError):
            raise IndependentReviewUnavailable('Independent OpenAI moderation unavailable') from None
        log.info('Independent source review provider=openai model=%s blocked=%s categories=%s elapsed_s=%.2f',
                 self.MODEL, decision.blocked, ','.join(decision.categories) or 'none',
                 time.monotonic() - started)
        return decision
