"""reAPI image adapter; temporary references live only during a task."""
from __future__ import annotations

import asyncio
import io
import logging
import warnings
import re
import secrets
import time
from pathlib import Path

import aiohttp
from aiohttp import web
from PIL import Image, ImageOps

from .timeweb_images import ImageProviderUncertain, PrimaryUnavailable
from .openai_images import OpenAIImageError, OpenAIImagesClient
from .openai_endpoint import openai_endpoint
from .safety_audit import audit_event, generation_audit_context


log = logging.getLogger(__name__)


class _TransientReAPIError(OpenAIImageError):
    """A safe-to-repeat status read failed; submissions must never be repeated."""


class ReferenceMedia:
    def __init__(self, directory: Path, public_url: str, ttl: int = 3600):
        self.directory = directory
        self.public_url = public_url.rstrip('/')
        self.ttl = ttl
        self.directory.mkdir(parents=True, exist_ok=True)

    def put(self, content: bytes, content_type: str) -> tuple[str, Path]:
        if not content_type.startswith('image/') or not content:
            raise ValueError('Reference must be an image')
        if content.startswith(b'\x89PNG'):
            extension = '.png'
        elif content.startswith(b'RIFF') and content[8:12] == b'WEBP':
            extension = '.webp'
        elif content.startswith((b'GIF87a', b'GIF89a')):
            extension = '.gif'
        else:
            extension = '.jpg'
        filename = secrets.token_hex(32) + extension
        path = self.directory / filename
        path.write_bytes(content)
        path.chmod(0o600)
        return f'{self.public_url}/{filename}', path

    async def serve(self, request: web.Request) -> web.StreamResponse:
        name = request.match_info['name']
        if not re.fullmatch(r'[a-f0-9]{64}\.(png|jpg|webp|gif)', name):
            raise web.HTTPNotFound()
        path = self.directory / name
        try:
            if time.time() - path.stat().st_mtime > self.ttl:
                path.unlink(missing_ok=True)
                raise web.HTTPNotFound()
        except FileNotFoundError:
            raise web.HTTPNotFound() from None
        return web.FileResponse(path, headers={'Cache-Control': 'no-store', 'X-Robots-Tag': 'noindex'})

    def purge(self) -> None:
        for path in self.directory.iterdir():
            if path.is_file() and time.time() - path.stat().st_mtime > self.ttl:
                path.unlink(missing_ok=True)


class ReAPIImagesClient(OpenAIImagesClient):
    """Keeps the existing analysis interface; all image generation uses reAPI."""
    BASE_URL = 'https://reapi.ai/api/v1'
    TASK_TIMEOUT = 900
    POLL_INTERVAL = 4
    MAX_RESULT_BYTES = 30 * 1024 * 1024
    SUNBURST_MODEL = 'gpt-image-2.5-sunburst'
    SUNBURST_MODELS = frozenset({SUNBURST_MODEL, SUNBURST_MODEL + '-official'})
    # Custom GPT Image dimensions must be multiples of 16 and <= 8,294,400 pixels.
    SUNBURST_SIZES = {
        '1k': {'1:1': '1024x1024', '2:3': '1024x1536', '16:9': '1536x864'},
        '2k': {'1:1': '2048x2048', '2:3': '1360x2048', '16:9': '2048x1152'},
        '4k': {'1:1': '2880x2880', '2:3': '2304x3456', '16:9': '3840x2160'},
    }

    def __init__(self, *args, reapi_key: str, media: ReferenceMedia,
                 media_session: aiohttp.ClientSession | None = None,
                 image_model: str = 'gpt-image-2.5-sunburst-official', resolution: str = '1k', **kwargs):
        super().__init__(*args, **kwargs)
        if image_model not in self.SUNBURST_MODELS | {'gemini-3-pro-image-preview', 'nano-banana-2.1', 'muse-image'}:
            raise ValueError('Unsupported reAPI image model')
        if resolution not in {'1k', '2k', '4k'}:
            raise ValueError('Unsupported image resolution')
        self.reapi_key = reapi_key
        self.model = image_model
        self.resolution = resolution
        self.media = media
        self.media_session = media_session
        self.timeweb = None

    async def _json(
        self, method: str, path: str, payload: dict | None = None, *, timeout: float = 60,
    ) -> dict:
        # Retry decisions belong to the task's overall deadline. A submission is
        # made once because its outcome may be ambiguous and charged.
        phase = 'task status request' if method == 'GET' else 'task submission'
        transient_error = _TransientReAPIError if method == 'GET' else OpenAIImageError
        try:
            async with self.session.request(
                method, self.BASE_URL + path, json=payload,
                headers={'Authorization': f'Bearer {self.reapi_key}'},
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as response:
                if response.status >= 400:
                    if method == 'POST' and response.status in {401, 402, 404, 429}:
                        raise PrimaryUnavailable(f'reAPI image rejected HTTP {response.status}')
                    # Provider bodies can echo customer prompts or signed URLs.
                    retryable = response.status in {408, 425, 429} or 500 <= response.status < 600
                    error = transient_error if retryable else OpenAIImageError
                    raise error(f'reAPI HTTP {response.status}')
                data = await response.json()
                if not isinstance(data, dict):
                    raise OpenAIImageError('Invalid reAPI response')
                return data
        except asyncio.TimeoutError:
            raise transient_error(f'reAPI {phase} timed out after {timeout:g} seconds') from None
        except aiohttp.ClientError:
            # aiohttp exception messages may contain private request URLs.
            raise transient_error(f'reAPI {phase} network error') from None

    async def _generate(
        self, prompt: str, urls: list[str], ratio: str, *, quality: str | None = None,
        model_override: str | None = None,
    ) -> bytes:
        model = model_override or self.model
        payload = {
            'model': model, 'prompt': prompt,
        }
        if model in self.SUNBURST_MODELS:
            ratio = '1:1'
            selected_quality = 'low' if self.timeweb and model_override is None else 'medium'
            if selected_quality not in {'auto', 'low', 'medium', 'high', 'xhigh', 'max'}:
                raise ValueError('Unsupported GPT Image quality')
            if ratio not in self.SUNBURST_SIZES[self.resolution]:
                raise ValueError('Unsupported GPT Image aspect ratio')
            payload.update(
                size='1024x1024',
                quality=selected_quality, output_format='jpeg',
            )
        elif model == 'muse-image':
            payload['aspect_ratio'] = '1:1'
        else:
            payload['resolution'] = self.resolution
            if model == 'gemini-3-pro-image-preview':
                payload['size'] = ratio
            else:
                payload['aspect_ratio'] = ratio
                payload['thinking_level'] = 'medium'
        if urls:
            payload['image_urls'] = urls
        task = await self._json('POST', '/images/generations', payload)
        task_id = task.get('id')
        if not isinstance(task_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', task_id):
            raise OpenAIImageError('reAPI returned no valid task id')
        await audit_event('provider_submitted', task_id=task_id, model=model)
        deadline = time.monotonic() + self.TASK_TIMEOUT
        last_poll_error = None

        def task_timeout() -> OpenAIImageError:
            detail = f'; last status error: {last_poll_error}' if last_poll_error else ''
            return OpenAIImageError(f'reAPI image task timed out after {self.TASK_TIMEOUT:g} seconds{detail}')

        while task.get('status') != 'completed':
            if task.get('status') in {'failed', 'cancelled', 'canceled', 'error'}:
                provider_error = task.get('error')
                code = str(provider_error.get('code', 'unknown')) if isinstance(provider_error, dict) else 'unknown'
                code = code if re.fullmatch(r'[A-Za-z0-9_-]{1,80}', code) else 'unknown'
                await audit_event('provider_failed', task_id=task_id,
                                  model=model, error_code=code)
                if code in {'80001', '80002', '80003', '80004', '80005', '80009'}:
                    raise PrimaryUnavailable(f'reAPI image task failed code={code}')
                raise OpenAIImageError('reAPI image task failed')
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise task_timeout()
            await asyncio.sleep(min(self.POLL_INTERVAL, remaining))
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise task_timeout()
            try:
                # Both the current request and all subsequent retries share the
                # accepted task's deadline, even when the provider is unavailable.
                async with asyncio.timeout(remaining):
                    task = await self._json('GET', f'/tasks/{task_id}', timeout=min(60, remaining))
            except _TransientReAPIError as exc:
                last_poll_error = str(exc)
            except asyncio.TimeoutError:
                last_poll_error = 'status request exceeded the task deadline'
                raise task_timeout() from None
        await audit_event('provider_completed', task_id=task_id, model=model)
        urls = (task.get('output') or {}).get('image_urls') or []
        if not urls or not isinstance(urls[0], str) or not urls[0].startswith('https://'):
            raise OpenAIImageError('reAPI returned no image')
        try:
            async with (self.media_session or self.session).get(
                urls[0], timeout=aiohttp.ClientTimeout(total=120),
            ) as response:
                if response.status != 200 or not response.headers.get('Content-Type', '').startswith('image/'):
                    raise OpenAIImageError('Cannot download reAPI result')
                if response.content_length is not None and response.content_length > self.MAX_RESULT_BYTES:
                    raise OpenAIImageError('Invalid reAPI image size')
                result = bytearray()
                async for chunk in response.content.iter_chunked(64 * 1024):
                    if len(result) + len(chunk) > self.MAX_RESULT_BYTES:
                        raise OpenAIImageError('Invalid reAPI image size')
                    result.extend(chunk)
                if not result:
                    raise OpenAIImageError('Invalid reAPI image size')
                if model == 'muse-image':
                    return await asyncio.to_thread(self._muse_result_png, bytes(result))
                return bytes(result)
        except asyncio.TimeoutError:
            raise OpenAIImageError('reAPI result download timed out after 120 seconds') from None
        except aiohttp.ClientError:
            raise OpenAIImageError('reAPI result download network error') from None

    @staticmethod
    def _muse_result_png(result):
        # MAX's existing uploader sends PNG/JPEG; preserve pixels without cropping.
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('error', Image.DecompressionBombWarning)
                with Image.open(io.BytesIO(result)) as image:
                    if image.width != image.height or image.width * image.height > 40_000_000:
                        raise ValueError('Unexpected Muse output dimensions')
                    image.load()
                    output = io.BytesIO()
                    image.save(output, format='PNG')
                    return output.getvalue()
        except Exception:
            raise OpenAIImageError('Invalid Muse output image') from None

    @staticmethod
    def _prepare_muse_references(images):
        # Muse permits 11 MB across all references. Leave room below that limit.
        limit = 10_500_000
        if not 1 <= len(images) <= 9:
            raise OpenAIImageError('Invalid Muse reference count')
        supported = {'image/jpeg', 'image/png', 'image/webp'}
        if sum(len(data) for data, _ in images) <= limit and all(
            kind in supported for _, kind in images
        ):
            return images
        prepared = []
        budget = limit // len(images)
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('error', Image.DecompressionBombWarning)
                for data, _ in images:
                    with Image.open(io.BytesIO(data)) as source:
                        if source.width * source.height > 40_000_000:
                            raise ValueError('Reference pixel limit')
                        im = ImageOps.exif_transpose(source)
                        im.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
                        if im.mode in {'RGBA', 'LA'} or 'transparency' in im.info:
                            rgba = im.convert('RGBA')
                            rgb = Image.new('RGB', rgba.size, 'white')
                            rgb.paste(rgba, mask=rgba.getchannel('A'))
                            im = rgb
                        else:
                            im = im.convert('RGB')
                        for quality in (92, 85, 75, 60):
                            output = io.BytesIO()
                            im.save(output, format='JPEG', quality=quality)
                            encoded = output.getvalue()
                            if len(encoded) <= budget:
                                break
                        else:
                            raise ValueError('Reference byte limit')
                        prepared.append((encoded, 'image/jpeg'))
        except Exception:
            raise OpenAIImageError('Cannot prepare reference images for Muse') from None
        return prepared

    async def _create_postcard(self, images, prompt, *, image_field='image', quality=None):
        if self.timeweb and self.model in self.SUNBURST_MODELS:
            return await self._timeweb_primary(images, prompt)
        return await self._reapi_postcard(images, prompt, quality=quality)

    async def _timeweb_primary(self, images, prompt):
        try:
            job_id, category = generation_audit_context()
            return await self.timeweb.generate(
                images, prompt, '1024x1024', self._muse_result_png,
                job_id=job_id, category=category,
            )
        except PrimaryUnavailable as exc:
            log.warning('Timeweb declined Piksi image; using reAPI: %s', exc)
        try:
            return await self._reapi_postcard(images, prompt, quality='low')
        except PrimaryUnavailable as exc:
            log.warning('reAPI declined Piksi image; using OpenAI: %s', exc)
        return await self.timeweb.generate(
            images, prompt, '1024x1024', self._muse_result_png, endpoint=openai_endpoint,
            key=self.api_key, model='gpt-image-2.5-sunburst', provider='openai',
        )

    async def _reapi_postcard(self, images, prompt, *, quality=None):
        if self.model == 'muse-image':
            images = await asyncio.to_thread(self._prepare_muse_references, images)
        self.media.purge()
        paths = []
        urls = []
        try:
            for content, content_type in images:
                url, path = self.media.put(content, content_type)
                paths.append(path)
                urls.append(url)
            if quality is not None:
                return await self._generate(prompt, urls, '2:3', quality=quality)
            return await self._generate(prompt, urls, '2:3')
        finally:
            for path in paths:
                path.unlink(missing_ok=True)

    async def generate_image(self, prompt: str, *, quality='medium', size='1024x1024') -> bytes:
        ratio = '1:1' if size == '1024x1024' else '16:9' if size in {'1536x1024', '1920x1080'} else '2:3'
        if self.timeweb and self.model in self.SUNBURST_MODELS:
            return await self._timeweb_primary([], prompt)
        return await self._generate(prompt, [], ratio, quality=quality)

    async def generate_partner_creative(self, prompt: str) -> bytes:
        return await self._generate(
            prompt, [], '1:1', quality='medium', model_override='gpt-image-2.5-sunburst-official'
        )
