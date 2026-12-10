"""Temporary primary image channel: GPT Image 2.5 Sunburst through PlusVibe.

Enabled with IMAGE_PRIMARY=plusvibe. The object takes the place of the Timeweb
client in ReAPIImagesClient and keeps its contract:

* PrimaryUnavailable / a definite PlusVibe failure -> the same request goes to
  Timeweb (the usual primary), whose errors then propagate unchanged;
* OpenAIImageError -> a content refusal, final, the generation is refunded;
* ImageProviderUncertain -> the outcome is unknown, nothing is generated again.
"""
from __future__ import annotations

import asyncio
import base64
import io
import logging
import os
from pathlib import Path
import re
import time

import aiohttp
from PIL import Image

from .openai_images import OpenAIImageError
from .timeweb_images import ImageProviderUncertain, PrimaryUnavailable

log = logging.getLogger(__name__)

RATIOS = ('1:1', '16:9', '9:16', '4:3', '3:4', '3:2', '2:3')
CONTENT_REFUSAL = re.compile(
    r'moderat|safety|policy|content|sensitive|nsfw|violat|prohibit|forbid|запрещ|модерац|цензур', re.I)


def _ratio(width: int, height: int) -> str:
    value = width / height
    return min(RATIOS, key=lambda r: abs(value - int(r.split(':')[0]) / int(r.split(':')[1])))


def aspect_ratio_for(size: str, images) -> str:
    match = re.fullmatch(r'(\d+)x(\d+)', size or '')
    if match:
        return _ratio(int(match.group(1)), int(match.group(2)))
    # "auto" follows the framing of the first source image.
    try:
        with Image.open(io.BytesIO(images[0][0])) as image:
            return _ratio(*image.size)
    except Exception:
        return '1:1'


def _fit(data: bytes, size: str) -> bytes:
    """Return PNG bytes in the size the rest of the bot expects."""
    match = re.fullmatch(r'(\d+)x(\d+)', size or '')
    with Image.open(io.BytesIO(data)) as image:
        image.load()
        if not match:
            return data
        target = (int(match.group(1)), int(match.group(2)))
        if image.size == target:
            return data
        # Same aspect ratio by construction; a mismatch is cropped centrally.
        scale = max(target[0] / image.width, target[1] / image.height)
        resized = image.convert('RGB').resize(
            (max(target[0], round(image.width * scale)), max(target[1], round(image.height * scale))),
            Image.LANCZOS)
        left = (resized.width - target[0]) // 2
        top = (resized.height - target[1]) // 2
        output = io.BytesIO()
        resized.crop((left, top, left + target[0], top + target[1])).save(output, format='PNG')
        return output.getvalue()


class PlusVibeImages:
    MODEL = 'gpt-image-2-5:white'
    BASE = 'https://plusvibeapi.ru'
    KEY_FILE = Path('/run/secrets/plusvibe-video.key')
    MAX_WAIT = 150.0
    MAX_RESPONSE = 58 * 1024 * 1024

    @classmethod
    def configured(cls, session, timeweb):
        key = os.getenv('PLUSVIBE_API_KEY', '').strip()
        if not key and cls.KEY_FILE.is_file():
            key = cls.KEY_FILE.read_text().strip()
        return cls(session, key, timeweb) if key and timeweb is not None else None

    def __init__(self, session, key, timeweb):
        self.session = session
        self.key = key
        self.timeweb = timeweb
        self.slots = asyncio.Semaphore(60)

    async def _reserve(self, reason, images, prompt, size, normalize, job_id, category):
        log.warning('PlusVibe image unavailable job=%s category=%s; using Timeweb: %s',
                    job_id or '-', category or '-', reason)
        # The submission receipt already exists, so before_submit is not repeated.
        return await self.timeweb.generate(images, prompt, size, normalize,
                                           job_id=job_id, category=category)

    async def generate(self, images, prompt, size, normalize, *, before_submit=None,
                       job_id=None, category=None, **other):
        if other:
            # Reserve-channel calls (another endpoint or provider) are not ours.
            return await self.timeweb.generate(images, prompt, size, normalize,
                                               before_submit=before_submit, job_id=job_id,
                                               category=category, **other)
        start = time.monotonic()
        headers = {'Authorization': 'Bearer ' + self.key}
        opts = {'aspect_ratio': aspect_ratio_for(size, images), 'resolution': '1K',
                'tier': 'sunburst', 'mode': 'image-to-image' if images else 'text-to-image'}
        encoded = [base64.b64encode(data).decode() for data, _mime in images]
        if len(encoded) == 1:
            opts['image_base64'] = encoded[0]
        elif encoded:
            opts['input_base64'] = encoded
        body = {'model': self.MODEL, 'prompt': prompt, 'opts': opts}
        async with self.slots:
            if before_submit is not None:
                await before_submit()
            reserve = (images, prompt, size, normalize, job_id, category)
            try:
                async with self.session.post(
                    self.BASE + '/api/media/generate', json=body, headers=headers,
                    timeout=aiohttp.ClientTimeout(total=60),
                ) as response:
                    status = response.status
                    payload = await response.json(content_type=None) if status < 500 else None
            except aiohttp.ClientConnectorError:
                return await self._reserve('connection could not be established', *reserve)
            except (aiohttp.ClientError, TimeoutError, ValueError):
                raise ImageProviderUncertain('plusvibe image outcome unknown (submit)') from None
            if status >= 500:
                raise ImageProviderUncertain(f'plusvibe image outcome unknown HTTP {status}')
            job = payload.get('jobId') if isinstance(payload, dict) else None
            if status >= 300 or not isinstance(job, str) or not job:
                # The request was not accepted: no job exists and nothing is charged.
                return await self._reserve(f'submit rejected HTTP {status}', *reserve)
            failures = 0
            url = None
            while time.monotonic() - start < self.MAX_WAIT:
                await asyncio.sleep(2)
                try:
                    async with self.session.get(
                        f'{self.BASE}/api/media/jobs/{job}', headers=headers,
                        timeout=aiohttp.ClientTimeout(total=20),
                    ) as response:
                        if response.status != 200:
                            raise ValueError(response.status)
                        state = await response.json(content_type=None)
                    failures = 0
                except (aiohttp.ClientError, TimeoutError, ValueError):
                    failures += 1
                    if failures >= 15:
                        raise ImageProviderUncertain('plusvibe image outcome unknown (poll)') from None
                    continue
                phase = state.get('status')
                if phase in {'success', 'succeeded', 'completed'}:
                    urls = state.get('resultUrls') or []
                    if not urls:
                        raise ImageProviderUncertain('plusvibe image finished without a result')
                    url = urls[0]
                    break
                if phase in {'failed', 'fail', 'error', 'canceled', 'cancelled'}:
                    detail = ' '.join(str(state.get(key) or '') for key in (
                        'errorCode', 'failReason', 'failReasonMessage', 'failMsg'))[:200]
                    if CONTENT_REFUSAL.search(detail):
                        log.warning('PlusVibe image rejected job=%s category=%s detail=%s',
                                    job_id or '-', category or '-', detail)
                        raise OpenAIImageError('plusvibe image rejected (content filter)')
                    return await self._reserve(f'job failed: {detail}', *reserve)
            if url is None:
                # Still running after MAX_WAIT: stop waiting and let Timeweb answer.
                return await self._reserve(f'no result in {int(self.MAX_WAIT)}s', *reserve)
            raw = None
            for attempt in range(3):
                try:
                    async with self.session.get(url, timeout=aiohttp.ClientTimeout(total=60)) as response:
                        if response.status != 200:
                            raise ValueError(response.status)
                        data = bytearray()
                        async for chunk in response.content.iter_chunked(65536):
                            data.extend(chunk)
                            if len(data) > self.MAX_RESPONSE:
                                raise ImageProviderUncertain('plusvibe image response too large')
                    raw = bytes(data)
                    break
                except (aiohttp.ClientError, TimeoutError, ValueError):
                    await asyncio.sleep(1 + attempt)
            if raw is None:
                raise ImageProviderUncertain('plusvibe image could not be downloaded')
            try:
                result = await asyncio.to_thread(normalize, await asyncio.to_thread(_fit, raw, size))
            except (OpenAIImageError, OSError, ValueError) as exc:
                raise ImageProviderUncertain('plusvibe returned an invalid image') from exc
            if not result:
                raise ImageProviderUncertain('plusvibe returned an empty image')
            log.info('plusvibe image completed model=%s quality=low size=%s elapsed_s=%.2f inputs=%s category=%s',
                     self.MODEL, size, time.monotonic() - start, len(images), category or '-')
            return result
