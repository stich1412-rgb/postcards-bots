"""One synchronous image submission, with explicit rejection and uncertain outcomes."""
from __future__ import annotations

import asyncio
import base64
import logging
import json
from pathlib import Path
import time

import aiohttp

from .openai_images import OpenAIImageError
from .timeweb_image_errors import correlation_id, read_rejection

log = logging.getLogger(__name__)


class PrimaryUnavailable(OpenAIImageError):
    """The provider did not accept the request, so a reserve can take it."""


class ImageProviderUncertain(OpenAIImageError):
    """The provider may have accepted the request. Do not generate again."""


class TimewebServerError(ImageProviderUncertain):
    """No image returned. Compensate a paid image job, never replay its POST."""


class TimewebImages:
    SERVER_ERRORS = frozenset({500, 502, 503, 504})
    MODEL = 'openai/gpt-image-2.5-sunburst'
    ENDPOINT = 'https://api.timeweb.ai/v1/'
    KEY_FILE = Path('/run/secrets/timeweb-images.key')
    MAX_RESPONSE = 58 * 1024 * 1024
    RESERVE_STATUSES = frozenset({401, 402, 404, 429})

    @classmethod
    def configured(cls, session):
        if not cls.KEY_FILE.is_file():
            return None
        key = cls.KEY_FILE.read_text().strip()
        if not key:
            raise ValueError('Timeweb image key is empty')
        return cls(session, key)

    def __init__(self, session, key):
        self.session = session
        self.key = key
        self.slots = asyncio.Semaphore(24)
        self.retry_after = 0.0

    async def generate(self, images, prompt, size, normalize, *, before_submit=None,
                       endpoint=None, key=None, model=None, provider='timeweb',
                       job_id=None, category=None):
        start = time.monotonic()
        if provider == 'timeweb' and (not Path('/app/data/allow-timeweb-images-20261216').is_file()
                or start < getattr(self, '_tw_open_until', 0)):
            raise PrimaryUnavailable('image circuit open; routing to reAPI')
        model = model or self.MODEL
        headers = {'Authorization': 'Bearer ' + (key or self.key)}
        options = dict(model=model, prompt=prompt, size=size, quality='low',
                       output_format='png', n=1)
        if images:
            form = aiohttp.FormData()
            for name, value in options.items():
                form.add_field(name, str(value))
            for index, (data, mime) in enumerate(images):
                extension = {'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp'}.get(mime)
                if extension is None:
                    raise OpenAIImageError('Unsupported image reference format')
                form.add_field('image[]' if len(images) > 1 else 'image', data,
                               filename=f'reference-{index + 1}.{extension}', content_type=mime)
            request = {'data': form}
            resource = 'images/edits'
        else:
            request = {'json': options}
            resource = 'images/generations'
        if provider == 'openai':
            headers['Host'] = 'api.openai.com'
        url = endpoint(resource) if endpoint else self.ENDPOINT + resource
        async with self.slots:
            if provider == 'timeweb' and time.monotonic() < max(self.retry_after, getattr(self, '_tw_open_until', 0)):
                raise PrimaryUnavailable('Timeweb image rate limit cooldown')
            if before_submit is not None:
                await before_submit()
            try:
                async with self.session.post(
                    url, headers=headers, allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=300), **request,
                ) as response:
                    status = response.status
                    if provider == 'timeweb' and status in self.SERVER_ERRORS:
                        now = time.monotonic()
                        recent = [t for t in getattr(self, '_tw_failures', []) if t > now - 60]
                        self._tw_failures = recent + [now]
                        if len(self._tw_failures) >= 3:
                            self._tw_open_until = now + 900
                            self._tw_failures = []
                            log.warning('Timeweb image circuit open for 900s after HTTP 5xx burst; last=%s', status)
                        raise TimewebServerError(f'timeweb image outcome unknown HTTP {status}; no replay')
                    if status in self.RESERVE_STATUSES:
                        if provider == 'timeweb' and status == 429:
                            try:
                                delay = float(response.headers.get('Retry-After', '5'))
                            except ValueError:
                                delay = 5
                            self.retry_after = time.monotonic() + min(60, max(1, delay))
                        raise PrimaryUnavailable(f'{provider} image rejected HTTP {status}')
                    if provider == 'timeweb' and status == 400:
                        rejection = await read_rejection(response)
                        log.warning(
                            'Timeweb image rejected http=400 job=%s category=%s size=%s inputs=%s '
                            'code=%s field=%s reason=%s request_id=%s reserve=none',
                            job_id or '-', category or 'unknown', size, len(images), rejection.code,
                            rejection.field, rejection.reason, correlation_id(response.headers),
                        )
                        raise OpenAIImageError(
                            f'timeweb image rejected HTTP 400 ({rejection.reason}; {rejection.code})')
                    # These responses can be content refusals. Keep the safety decision.
                    if status in {400, 403, 413, 415, 422}:
                        raise OpenAIImageError(f'{provider} image rejected HTTP {status}')
                    if status != 200:
                        raise ImageProviderUncertain(f'{provider} image outcome unknown HTTP {status}')
                    body = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        body.extend(chunk)
                        if len(body) > self.MAX_RESPONSE:
                            raise ImageProviderUncertain(f'{provider} image response too large')
                payload = json.loads(body)
                item, = payload['data']
                raw = base64.b64decode(item['b64_json'], validate=True)
                try:
                    result = await asyncio.to_thread(normalize, raw)
                except OpenAIImageError as exc:
                    raise ImageProviderUncertain(f'{provider} returned an invalid image') from exc
                if not result:
                    raise ValueError('Empty image')
            except aiohttp.ClientConnectorError:
                raise PrimaryUnavailable(f'{provider} image connection could not be established') from None
            except (aiohttp.ClientError, TimeoutError, ValueError, TypeError, KeyError) as exc:
                raise ImageProviderUncertain(f'{provider} image outcome unknown ({type(exc).__name__})') from None
            usage = payload.get('usage')
            usage = usage if isinstance(usage, dict) else {}
            log.info('%s image completed model=%s quality=low size=%s elapsed_s=%.2f input_tokens=%s output_tokens=%s',
                     provider, model, size, time.monotonic() - start,
                     usage.get('input_tokens'), usage.get('output_tokens'))
            return result
