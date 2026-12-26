"""Official reAPI image adapter; input photos exist only for the running task."""
from __future__ import annotations

import asyncio
import logging
import io

from PIL import Image, ImageOps, UnidentifiedImageError
from pathlib import Path
import json
from .image_jobs import ImageJobs, atomic_write
from .image_format import normalize_provider_image
from .reference_scene import SUPPORTED_ASPECT_RATIOS
import re
import secrets
import time
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web

from .timeweb_images import ImageProviderUncertain, PrimaryUnavailable, TimewebServerError
from .openai_images import OpenAIImageError, apply_photo_proportion_requirements
from .reapi_rate_limit import ReAPIRequestLimiter
from .media_download import event as media_download_event, download_slot, media_session

log = logging.getLogger(__name__)



def reapi_allows_openai(error):
    # A missing POST reply, polling timeout, or CDN failure can all follow
    # an accepted billable generation. Only confirmed technical rejects route onward.
    return bool(re.fullmatch(r'reAPI (?:POST HTTP (?:401|402|404|429)|task failed code=(?:80001|80002|80003|80004|80005|80009))', str(error)))


class ReAPIImageError(OpenAIImageError):
    pass


class ImageSubmissionUncertain(ReAPIImageError):
    pass

class TemporaryImageStore:
    PATH = "/reapi-input/"

    def __init__(self, public_url: str, *, ttl: float = 960, directory: Path | None = None):
        parsed = urlsplit(public_url)
        if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
            raise ValueError("Temporary image origin must be HTTPS")
        self.origin = public_url.rstrip("/")
        self.ttl = ttl
        self.directory = directory
        if directory is not None:
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._items: dict[str, tuple[float, bytes, str]] = {}

    def put(self, image: bytes, content_type: str) -> str:
        now = time.monotonic()
        for token, (expires, _, _) in list(self._items.items()):
            if expires <= now:
                self._items.pop(token, None)
        if content_type not in {"image/png", "image/jpeg", "image/webp", "image/gif"}:
            raise ReAPIImageError("Unsupported input image type")
        token = secrets.token_urlsafe(32)
        if self.directory is None:
            self._items[token] = (now + self.ttl, image, content_type)
        else:
            atomic_write(self.directory / token, image)
            atomic_write(self.directory / (token + '.json'), json.dumps(
                {'expires': time.time() + self.ttl, 'mime': content_type}).encode())
        return self.origin + self.PATH + token

    def revoke(self, urls: list[str]) -> None:
        for url in urls:
            token = url.rsplit("/", 1)[-1]
            if not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):
                continue
            self._items.pop(token, None)
            if self.directory is not None:
                (self.directory / token).unlink(missing_ok=True)
                (self.directory / (token + '.json')).unlink(missing_ok=True)

    def prune(self) -> None:
        if self.directory is not None:
            for path in self.directory.glob('*.json'):
                if json.loads(path.read_text())['expires'] <= time.time():
                    self.revoke([path.stem])

    async def handle(self, request: web.Request) -> web.Response:
        token = request.match_info["token"]
        if not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):
            raise web.HTTPNotFound()
        if self.directory is not None:
            try:
                metadata = json.loads((self.directory / (token + '.json')).read_text())
                if metadata['expires'] <= time.time():
                    self.revoke([token])
                    raise web.HTTPNotFound()
                return web.Response(body=(self.directory / token).read_bytes(),
                                    content_type=metadata['mime'], headers=self.response_headers())
            except FileNotFoundError:
                raise web.HTTPNotFound() from None
        item = self._items.get(token)
        if item is None:
            raise web.HTTPNotFound()
        expires, image, mime = item
        if expires <= time.monotonic():
            self._items.pop(token, None)
            raise web.HTTPNotFound()
        return web.Response(body=image, content_type=mime, headers=self.response_headers())

    @staticmethod
    def response_headers():
        return {
            "Cache-Control": "no-store, private", "X-Robots-Tag": "noindex, nofollow",
            "X-Content-Type-Options": "nosniff",
        }


RESULT_PAIR_SIZE = "1008x1008"
RESULT_PAIR_QUALITY = "low"

# Native channel templates and reference scenes use Sunburst Low. Keep the
# selected model local to a request: the same client also handles Muse work.
TEMPLATE_REFERENCE_MODEL = "gpt-image-2.5-sunburst-official"
TEMPLATE_REFERENCE_QUALITY = "low"
SUNBURST_REFERENCE_SIZES = {
    "1:1": "1008x1008", "16:9": "1536x864", "9:16": "864x1536",
    "4:3": "1536x1152", "3:4": "1152x1536",
    "3:2": "1536x1024", "2:3": "1024x1536",
}


class ReAPIImagesClient:
    async def analyze_photo(self, photo, content_type, mode):
        return await self.analysis_client.analyze_photo(photo, content_type, mode)

    BASE_URL = "https://reapi.ai/api/v1"
    MAX_OUTPUT_BYTES = 40 * 1024 * 1024

    def __init__(self, api_key, session, analysis_client, store, *,
                 model="gpt-image-2.5-sunburst-official", quality="medium",
                 size="1024x1536", max_wait=900.0, poll_interval=2.0,
                 limiter: ReAPIRequestLimiter | None = None, jobs: ImageJobs | None = None):
        if model not in {"gpt-image-2.5-sunburst-official", "muse-image"}:
            raise ValueError("Unsupported reAPI image model")
        self.analysis_client = analysis_client
        self.jobs = jobs
        self.fallback = None
        self.timeweb = None
        self.reapi_only = False
        self._api_key = api_key
        self.session = session
        self.store = store
        self.model = model
        # Muse has no quality tier or pixel-size parameter. Native image actions
        # use per-category framing; the provider selects output resolution.
        self.quality = "model_default" if model == "muse-image" else "low"
        self.size = "1:1" if model == "muse-image" else RESULT_PAIR_SIZE
        self.max_wait, self.poll_interval = max_wait, poll_interval
        self.limiter = limiter or ReAPIRequestLimiter()

    async def create_postcard(self, photo, content_type, prompt, *, quality=None, job_id=None):
        return await self._generate([(photo, content_type)], prompt,
                                    quality or self.quality, self.size, job_id=job_id)

    async def create_postcard_multi(self, images, prompt, *, quality=None, job_id=None):
        if not 2 <= len(images) <= 4:
            raise ValueError("Expected 2 to 4 input images")
        return await self._generate(images, prompt, quality or self.quality, self.size, job_id=job_id)

    async def create_group_photo(self, images, prompt):
        """One square output for one native joint-photo action."""
        if not 1 <= len(images) <= 4:
            raise ValueError("Expected 1 to 4 joint-photo input images")
        return await self._generate(images, prompt, "medium", RESULT_PAIR_SIZE,
                                    category="group_photo")

    async def create_channel_template(self, images, prompt):
        """One square result from the template text and the user's identity photo."""
        if len(images) != 1:
            raise ValueError("Expected exactly one user identity image")
        return await self._generate(images, prompt, "medium", RESULT_PAIR_SIZE,
                                    category="channel_template")

    async def create_reference_photo(self, images, prompt, *, aspect_ratio):
        """One result from the scene brief and the sole user identity image."""
        if len(images) != 1:
            raise ValueError("Expected exactly one user identity image")
        return await self._generate(images, prompt, "medium", RESULT_PAIR_SIZE,
                                    category="reference_photo", aspect_ratio=aspect_ratio)

    async def create_interactive_image(self, images, prompt, *, category):
        """One result with per-category framing for a native interactive image action."""
        if not 1 <= len(images) <= 4:
            raise ValueError("Expected 1 to 4 input images")
        return await self._generate(images, prompt, "medium", RESULT_PAIR_SIZE,
                                    category=category)

    async def create_text_image(self, prompt, *, category):
        """One result drawn from the prompt alone, without source photos."""
        return await self._generate([], prompt, "medium", RESULT_PAIR_SIZE, category=category)

    async def create_postcard_pair(self, images, prompt, *, second_prompt=None, category=None):
        """Legacy Sunburst pair API; native interactive actions are singles."""
        if self.model == "muse-image":
            raise ValueError("Muse Image returns one image per native action")
        if not 1 <= len(images) <= 4:
            raise ValueError("Expected 1 to 4 input images")
        metadata = {"category": category} if category is not None else {}
        if second_prompt is None:
            return await self._generate(images, prompt, RESULT_PAIR_QUALITY,
                                        RESULT_PAIR_SIZE, n=2, **metadata)
        if not isinstance(second_prompt, str) or not second_prompt.strip() or second_prompt == prompt:
            raise ValueError("Expected a distinct nonempty second prompt")
        # Settle BOTH tasks even if one fails, with no automatic POST replay.
        # The native parent retains its one debit and all-or-nothing safety review.
        results = await asyncio.gather(
            self._generate(images, prompt, RESULT_PAIR_QUALITY, RESULT_PAIR_SIZE, **metadata),
            self._generate(images, second_prompt, RESULT_PAIR_QUALITY, RESULT_PAIR_SIZE, **metadata),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, BaseException):
                raise result
        return tuple(results)

    async def generate_image(self, prompt, *, quality="medium", size="1024x1024"):
        return await self._generate([], prompt, quality, size)

    async def _request_json(self, method, path, *, payload=None):
        # Only an explicit 429 permits resubmission. A lost POST response can
        # represent an accepted, billable task and must never be replayed.
        for attempt in range(4):
            try:
                await self.limiter.acquire()
                async with self.session.request(
                    method, self.BASE_URL + path,
                    headers={"Authorization": f"Bearer {self._api_key}",
                             "User-Agent": "max-postcard-bot/1.0"},
                    json=payload, timeout=aiohttp.ClientTimeout(total=60),
                    allow_redirects=False,
                ) as response:
                    status = response.status
                    if status == 429 or (method == "GET" and status >= 500):
                        if attempt < 3:
                            retry_after = response.headers.get("Retry-After", "")
                            try:
                                delay = min(30.0, max(1.0, float(retry_after)))
                            except ValueError:
                                delay = 2 ** attempt
                            if status == 429:
                                self.limiter.defer(delay)
                            await asyncio.sleep(delay)
                            continue
                    if not 200 <= status < 300:
                        raise ReAPIImageError(f"reAPI {method} HTTP {status}")
                    data = await response.json(content_type=None)
                    if not isinstance(data, dict):
                        raise ReAPIImageError("Invalid reAPI response")
                    return data
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                if method == "GET" and attempt < 3:
                    await asyncio.sleep(2 ** attempt)
                    continue
                raise ReAPIImageError(f"reAPI {method} transport or response error") from None
        raise ReAPIImageError("reAPI retry limit exceeded")

    @classmethod
    def _normalize_output(cls, data):
        # The provider sometimes returns WebP despite output_format=png.
        # Decode the actual bytes; neither the URL suffix nor MIME is authoritative.
        try:
            with Image.open(io.BytesIO(data)) as image:
                fmt = image.format
                if fmt not in {"PNG", "WEBP", "JPEG"}:
                    raise ReAPIImageError("Unsupported reAPI output image format")
                if image.width * image.height > 16 * 1024 * 1024:
                    raise ReAPIImageError("reAPI output dimensions too large")
                if getattr(image, "n_frames", 1) != 1:
                    raise ReAPIImageError("Animated reAPI output is not supported")
                image.verify()
            with Image.open(io.BytesIO(data)) as image:
                image.load()
                if fmt == "PNG":
                    return data
                converted = ImageOps.exif_transpose(image)
                converted = converted.convert("RGBA" if "A" in converted.getbands() else "RGB")
                output = io.BytesIO()
                converted.save(output, format="PNG")
                result = output.getvalue()
                if len(result) > cls.MAX_OUTPUT_BYTES:
                    raise ReAPIImageError("reAPI output too large")
                log.info("reAPI output normalized format=%s width=%s height=%s",
                         fmt, converted.width, converted.height)
                return result
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError,
                Image.DecompressionBombError) as exc:
            raise ReAPIImageError("Invalid reAPI output image") from None

    async def _download(self, url):
        try:
            result = await self._download_image_result(url)
        except Exception:
            media_download_event('failure', 'image')
            raise
        media_download_event('success', 'image')
        return result

    async def _download_image_result(self, url):
        parsed = urlsplit(url)
        if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
            raise ReAPIImageError("Invalid reAPI output URL")
        for attempt in range(3):
            try:
                # Provider credentials are deliberately absent on CDN requests.
                async with download_slot('image'):
                    async with media_session(self.session).get(url, timeout=aiohttp.ClientTimeout(total=90)) as response:
                        if (response.status == 429 or 500 <= response.status < 600) and attempt < 2:
                            try:
                                delay = min(30.0, max(1.0, float(response.headers.get("Retry-After", ""))))
                            except ValueError:
                                delay = 2 ** attempt
                            media_download_event('retry', 'image')
                            await asyncio.sleep(delay)
                            continue
                        if response.status != 200:
                            raise ReAPIImageError(f"reAPI output HTTP {response.status}")
                        data = bytearray()
                        async for chunk in response.content.iter_chunked(65536):
                            data.extend(chunk)
                            if len(data) > self.MAX_OUTPUT_BYTES:
                                raise ReAPIImageError("reAPI output too large")
                        return await asyncio.to_thread(self._normalize_output, bytes(data))
            except (aiohttp.ClientError, asyncio.TimeoutError):
                if attempt == 2:
                    raise ReAPIImageError("reAPI output download failed") from None
                media_download_event('retry', 'image')
                await asyncio.sleep(2 ** attempt)
        raise ReAPIImageError("reAPI output download failed")

    @staticmethod
    def _input_sizes(images):
        """Diagnostic dimensions only: no pixels, identities, URLs or prompts."""
        sizes = []
        for data, _mime in images:
            try:
                with Image.open(io.BytesIO(data)) as image:
                    sizes.append(f"{image.width}x{image.height}")
            except Exception:
                sizes.append("unknown")
        return ",".join(sizes) or "none"

    async def _generate(self, images, prompt, quality, size, *, n=1, category=None, aspect_ratio=None, job_id=None):
        if type(n) is not int or n not in (1, 2):
            raise ValueError("Expected one or two outputs")
        if category is not None and (not isinstance(category, str) or
                                     not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", category)):
            raise ValueError("Invalid diagnostic image category")
        if aspect_ratio is not None and (category != "reference_photo" or aspect_ratio not in SUPPORTED_ASPECT_RATIOS):
            raise ValueError("Invalid reference aspect ratio")
        if category == "reference_photo" and aspect_ratio is None:
            raise ValueError("Reference aspect ratio is required")
        from .openai_image_fallback import IMAGE_REQUEST
        ctx = IMAGE_REQUEST.get()
        job_id = job_id or (ctx.job_id if ctx and ctx.kind == 'image' else None)
        durable = self.jobs is not None and job_id is not None
        record = self.jobs.get(job_id) if durable else None
        if record and record['phase'] == 'ready':
            return self.jobs.result(job_id)
        if record and record['phase'] in {'submitting','delivering','review'}:
            raise ImageSubmissionUncertain('Image request requires review; no provider replay')
        model = self.model
        if model == "muse-image" and category in {"channel_template", "reference_photo"}:
            model = TEMPLATE_REFERENCE_MODEL
            quality = TEMPLATE_REFERENCE_QUALITY
            aspect_ratio = aspect_ratio if category == "reference_photo" else "1:1"
            size = SUNBURST_REFERENCE_SIZES[aspect_ratio]
        if model == "gpt-image-2.5-sunburst-official":
            quality = "low"
            if category == "cleanup":
                # Auto follows the source framing without stretching it square.
                aspect_ratio, size = None, "auto"
            elif category == "reference_photo":
                size = SUNBURST_REFERENCE_SIZES[aspect_ratio]
            else:
                aspect_ratio, size = "1:1", RESULT_PAIR_SIZE
        if self.model in {"muse-image", "gpt-image-2.5-sunburst-official"}:
            # Keep source limits compatible with the existing image reserve.
            # Validate before publishing references or reserving provider credits.
            # Keep original bytes and resolution; never silently resize sources.
            if n != 1:
                raise ValueError("Image actions support exactly one output")
            if not (record and record.get("provider_task_id")) and (not isinstance(prompt, str) or not prompt.strip()):
                raise ValueError("Image actions require a nonempty prompt")
            if len(images) > 9:
                raise ReAPIImageError("Image actions accept at most 9 references")
            if any(mime not in {"image/png", "image/jpeg", "image/webp"}
                   for _image, mime in images):
                raise ReAPIImageError("Image actions require PNG, JPEG or WebP references")
            if sum(len(image) for image, _mime in images) > 11_000_000:
                raise ReAPIImageError("Image references exceed the 11 MB limit")
        use_timeweb = (not self.reapi_only and self.timeweb is not None and model == "gpt-image-2.5-sunburst-official"
                       and quality == "low" and not (record and record.get("provider_task_id"))
                       and ctx is not None and ctx.kind in {"image", "draft"}
                       and not (self.fallback and self.fallback.has_attempt()))
        if use_timeweb:
            submitted = False

            async def begin_timeweb():
                nonlocal submitted
                if durable:
                    self.jobs.update(job_id, phase="submitting", image_provider="timeweb")
                submitted = True

            prepared = apply_photo_proportion_requirements(prompt) if images else prompt
            try:
                result = await self.timeweb.generate(
                    images, prepared, size, self._normalize_output, before_submit=begin_timeweb,
                    job_id=ctx.job_id, category=category,
                )
            except TimewebServerError as exc:
                # Keep the submitting journal intact until the existing durable
                # refund path closes it. Never retry this job on another provider.
                if ctx.kind == "image":
                    raise
                raise ImageSubmissionUncertain(str(exc)) from None
            except ImageProviderUncertain as exc:
                raise ImageSubmissionUncertain(str(exc)) from None
            except OpenAIImageError as exc:
                if submitted and durable:
                    self.jobs.update(job_id, phase="prepared", image_provider="reapi")
                if not isinstance(exc, PrimaryUnavailable):
                    raise
                log.warning("Timeweb declined image; using reAPI: %s", exc)
            else:
                if durable:
                    self.jobs.save_result(job_id, result)
                return result
        urls = []
        started = time.monotonic()
        task_id = record.get('provider_task_id') if record else None
        try:
            if task_id:
                urls = record.get('input_urls', [])
            else:
                for image, mime in images:
                    urls.append(self.store.put(image, mime))
            if images:
                prompt = apply_photo_proportion_requirements(prompt)
            input_sizes = await asyncio.to_thread(self._input_sizes, images)
            if model == "muse-image":
                payload = {"model": model, "prompt": prompt, "n": 1}
                if category == "cleanup":
                    # reAPI auto follows the source shape when this field is absent.
                    # The literal aspect_ratio="auto" is not accepted by Muse.
                    aspect_ratio = None
                elif category == "reference_photo":
                    # Framing was measured from the scene before removing its pixels.
                    pass
                else:
                    aspect_ratio = "1:1"
                if aspect_ratio is not None:
                    payload["aspect_ratio"] = aspect_ratio
                effective_quality, effective_size = "model_default", aspect_ratio or "source_auto"
            else:
                payload = {"model": model, "prompt": prompt,
                           "quality": quality, "size": size, "output_format": "png", "n": n,
                           "moderation": "auto"}
                effective_quality, effective_size = quality, size
            if urls:
                payload["image_urls"] = urls
            if self.fallback and self.fallback.has_attempt():
                raise ImageSubmissionUncertain("Previous provider attempt requires review; no replay")
            async with asyncio.timeout(self.max_wait):
                if task_id is None:
                    if durable:
                        self.jobs.update(job_id, phase='submitting', input_urls=urls)
                    task = await self._request_json("POST", "/images/generations", payload=payload)
                else:
                    task = await self._request_json('GET', '/tasks/'+task_id)
                task_id = task_id or task.get("id")
                if not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", task_id):
                    raise ReAPIImageError("reAPI did not return a valid task ID")
                if durable:
                    self.jobs.update(job_id, phase='submitted', provider_task_id=task_id)
                log.info("reAPI image submitted task=%s model=%s quality=%s size=%s inputs=%s",
                         task_id, model, effective_quality, effective_size, len(images))
                while True:
                    status = task.get("status")
                    if status == "completed":
                        output = task.get("output") or {}
                        outputs = output.get("image_urls") if isinstance(output, dict) else None
                        if (not isinstance(outputs, list) or len(outputs) != n
                                or not all(isinstance(url, str) and url for url in outputs)
                                or len(set(outputs)) != n):
                            raise ReAPIImageError("reAPI completed task has wrong image count")
                        # Settle all downloads before reporting a partial failure.
                        results = await asyncio.gather(
                            *(self._download(url) for url in outputs), return_exceptions=True,
                        )
                        for value in results:
                            if isinstance(value, BaseException):
                                raise value
                        result = results[0] if n == 1 else tuple(results)
                        usage = task.get("usage") or {}
                        credits = usage.get("credits") if isinstance(usage, dict) else None
                        if not isinstance(credits, (int, float)):
                            credits = None
                        log.info("reAPI image completed task=%s quality=%s size=%s credits=%s outputs=%s elapsed_s=%.2f input_sizes=%s category=%s model=%s",
                                 task_id, effective_quality, effective_size, credits, n, time.monotonic() - started, input_sizes, category or "unknown", model)
                        if durable:
                            self.jobs.save_result(job_id, result)
                        return result
                    if status == "failed":
                        if durable:
                            self.jobs.update(job_id, phase="failed")
                        error = task.get("error") or {}
                        code = error.get("code") if isinstance(error, dict) else None
                        code = code if isinstance(code, int) else "unknown"
                        raise ReAPIImageError(f"reAPI task failed code={code}")
                    if status not in {"processing", "pending", "queued"}:
                        raise ReAPIImageError("Invalid reAPI task status")
                    await asyncio.sleep(self.poll_interval)
                    task = await self._request_json("GET", f"/tasks/{task_id}")
        except (TimeoutError, ReAPIImageError) as exc:
            failure = ReAPIImageError("reAPI image task timed out") if isinstance(exc, TimeoutError) else exc
            if use_timeweb and not reapi_allows_openai(failure):
                if str(failure).startswith("reAPI task failed code=") or re.fullmatch(
                    r"reAPI POST HTTP (?:400|403|413|415|422)", str(failure),
                ):
                    raise failure from None
                raise ImageSubmissionUncertain(str(failure)) from None
            raise failure from None
        finally:
            if not durable or (self.jobs.get(job_id) or {}).get('phase') in {'ready','done','failed'}:
                self.store.revoke(urls)

    async def resume(self, job_id):
        record = self.jobs.get(job_id)
        if record['phase'] == 'ready':
            return self.jobs.result(job_id)
        return await self._generate([], '', self.quality, self.size, job_id=job_id)
