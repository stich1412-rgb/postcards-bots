"""One durable secondary Muse Video attempt per sponsored animation.

No balance mutations. Never replay an ambiguous POST. Primary IDs and both
providers' terminal outcomes are retained even when the other result is selected.
"""
from __future__ import annotations

import asyncio
import fcntl
import json
import logging
import os
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp

from .generation_recovery import _io, _write, wait_uninterrupted
from .reapi_video import ReAPIError, ReAPIVideoResult
from .reapi_rate_limit import ReAPIRequestLimiter

log = logging.getLogger(__name__)
ID = re.compile(r'[A-Za-z0-9_-]{1,160}\Z')


class SeedVideoDeferred(RuntimeError): pass
class SeedVideoUncertain(RuntimeError): pass
class SeedVideoFailed(RuntimeError): pass


class SeedRouterError(RuntimeError):
    def __init__(self, status, code):
        self.status, self.code = status, str(code)
        super().__init__(f'SeedRouter HTTP {status} code {code}')


def technical_error(exc):
    """Only operational failures, never safety refusals or invalid input."""
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, ReAPIError):
            if exc.code in {'80006', '80007'} or exc.code.startswith('2'):
                return False
            return (exc.code in {'80001','80002','80003','80004','80005','80009',
                                 'network_error','poll_timeout','invalid_response'}
                    or exc.status in {0,408,429} or exc.status >= 500)
        if isinstance(exc, (aiohttp.ClientError, asyncio.TimeoutError, OSError)):
            return True
        exc = exc.__cause__
    return False


def result_from_task(task, provider, task_id):
    if task.get('status') != 'completed': return None
    output = task.get('output') or {}
    url = output.get('video_url') if provider == 'seedrouter' else next(iter(output.get('video_urls') or []), None)
    if not isinstance(url, str): raise SeedVideoDeferred('Completed video has no URL')
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or not parsed.netloc or parsed.username or parsed.password:
        raise SeedVideoDeferred('Invalid video result URL')
    credits = (task.get('usage') or {}).get('credits') if provider == 'reapi' else None
    return ReAPIVideoResult(task_id, url, int(credits) if credits is not None else None)


class SeedRouterVideoClient:
    BASE_URL = 'https://api.seedrouter.ai/v1'

    def __init__(self, session, key):
        self.session, self.key = session, key
        self.limiter = ReAPIRequestLimiter(15)

    async def request(self, method, path, payload=None):
        # No implicit POST retries, redirects or reflected provider bodies/logs.
        try:
            await self.limiter.acquire()
            async with self.session.request(method, self.BASE_URL + path,
                    headers={'Authorization': 'Bearer '+self.key,
                             'Content-Type':'application/json', 'User-Agent':'Mozilla/5.0'},
                    json=payload, allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=40 if method == 'POST' else 15)) as response:
                try: data = await response.json(content_type=None)
                except Exception: raise SeedRouterError(response.status, 'invalid_json')
                if not isinstance(data, dict): raise SeedRouterError(response.status, 'invalid_json')
                if response.status >= 300:
                    raise SeedRouterError(response.status, (data.get('error') or {}).get('code','unknown'))
                return data
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise SeedRouterError(0, 'network_error') from exc

    async def submit(self, image_url, prompt):
        data = await self.request('POST','/videos/generations',{
            'model':'muse-video','image_urls':[image_url], 'prompt':prompt,
            'duration':10,'resolution':'720p','aspect_ratio':'9:16','audio':True,'n':1})
        task_id = data.get('id')
        if not isinstance(task_id,str) or not ID.fullmatch(task_id):
            raise SeedRouterError(200,'missing_task_id')
        return task_id

    async def get(self, task_id):
        if not ID.fullmatch(task_id): raise ValueError('Invalid task id')
        return await self.request('GET','/tasks/'+task_id)


class GiftVideoFallback:
    timeout_seconds = 240
    poll_seconds = 10

    @classmethod
    def configured(cls, pipeline):
        path = os.getenv('SEEDROUTER_API_KEY_FILE','').strip()
        if not path: return None
        key = Path(path).read_text().strip()
        if not key: raise ValueError('Empty SeedRouter key file')
        apipool_path=os.getenv('APIPOOL_API_KEY_FILE','').strip()
        if apipool_path:
            apipool_key=Path(apipool_path).read_text().strip()
            if not apipool_key:raise ValueError('Empty APIPool key file')
            from .apipool_video import APIPoolVideoClient,GiftVideoChain
            return GiftVideoChain(pipeline,SeedRouterVideoClient(pipeline.video.session,key),
                                  APIPoolVideoClient(pipeline.video.session,apipool_key))
        return cls(pipeline, SeedRouterVideoClient(pipeline.video.session, key))

    def __init__(self, pipeline, client):
        self.pipeline, self.client = pipeline, client

    async def _read(self, path, video_id):
        if not path.exists(): return {'version':1,'video_id':video_id}
        data = await asyncio.to_thread(lambda: json.loads(path.read_text()))
        if data.get('version') != 1 or data.get('video_id') != video_id:
            raise SeedVideoUncertain('Fallback journal identity mismatch')
        return data

    async def _save(self, path, state):
        await _io(_write,path,state)

    async def _primary(self, task_id, timeout=15):
        # Bound a GET including the existing limiter/retry loop. GET cancellation
        # is safe; it never submits a second provider generation.
        return await asyncio.wait_for(self.pipeline.video._request_json(
            'GET','/tasks/'+task_id,retry_network=True),timeout=timeout)

    async def _select(self, path, state, task, provider, task_id):
        result = result_from_task(task,provider,task_id)
        if result is None: return None
        state['selected'] = {'provider':provider,'task_id':task_id,
                             'video_url':result.video_url,'credits':result.credits}
        state['selected_at'] = int(time.time())
        await self._save(path,state)
        log.info('Gift video selected video=%s provider=%s task=%s', state['video_id'],provider,task_id)
        return result

    async def run(self, job, submit_primary):
        if not job.is_animation_gift: raise ValueError('Fallback is gift-only')
        folder = self.pipeline.folder(job.video_id)
        folder.mkdir(parents=True,exist_ok=True,mode=0o700)
        lock = os.open(folder/'video-fallback.lock',os.O_RDWR|os.O_CREAT,0o600)
        try:
            try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError: raise SeedVideoDeferred('Another owner is handling this gift')
            return await self._run(job,submit_primary,folder/'video-fallback.json')
        finally: os.close(lock)

    async def _grok(self, job, path, state):
        """One durable Grok1.0 attempt after a confirmed Muse80003 failure."""
        if state.get('blocked'):
            raise SeedVideoFailed('Video rejected; no provider fallback')
        if state.get('grok_terminal'):
            raise SeedVideoFailed('Grok gift fallback failed')
        task_id = state.get('grok_task_id')
        if not task_id:
            if state.get('grok_claimed_at'):
                raise SeedVideoUncertain('Grok gift submission has no confirmed ID')
            portrait_url = await self.pipeline.portrait(job)
            from .animation_gift import GIFT_VIDEO_PROMPT
            async def submit_and_save():
                state['grok_claimed_at'] = int(time.time())
                state.setdefault('grok_reason', 'primary_terminal_80003')
                await self._save(path,state)  # claim durable BEFORE billable POST
                log.warning('Gift Grok fallback started video=%s reason=%s',job.video_id,state['grok_reason'])
                try:
                    task = await self.pipeline.video._request_json(
                        'POST','/videos/generations',json={
                            'model':'grok-imagine-1.0-video','image_urls':[portrait_url],
                            'prompt':GIFT_VIDEO_PROMPT,'duration':6,
                            'quality':'480p','size':'9:16',
                        },retry_network=False)
                    accepted = task.get('id') or task.get('task_id')
                    if not isinstance(accepted,str) or not ID.fullmatch(accepted):
                        raise ReAPIError(200,'invalid_response','Task id is missing')
                except ReAPIError as exc:
                    state['grok_submit_error'] = {'status':exc.status,'code':str(exc.code)}
                    if exc.status in {400,401,402,403,404,413,422,429}:
                        state['grok_terminal'] = {'status':'rejected','code':str(exc.code)}
                        await self._save(path,state)
                        raise SeedVideoFailed('Grok gift request explicitly rejected') from exc
                    state['grok_uncertain'] = True
                    await self._save(path,state)
                    raise SeedVideoUncertain('Grok gift submission has no confirmed ID') from exc
                state['grok_task_id'] = accepted
                while True:
                    try:
                        await self._save(path,state)
                        return accepted
                    except OSError:
                        log.error('Retaining accepted Grok gift ID video=%s',job.video_id)
                        await asyncio.sleep(5)
            owner=asyncio.create_task(submit_and_save(),name='gift-grok-submit-'+job.video_id)
            try: task_id = await asyncio.shield(owner)
            except asyncio.CancelledError:
                await wait_uninterrupted(owner)
                raise
        started_run = time.monotonic()
        while True:
            try: task = await self._primary(task_id,15)
            except (ReAPIError,aiohttp.ClientError,asyncio.TimeoutError) as exc:
                raise SeedVideoDeferred('Grok gift polling unavailable') from exc
            if task.get('status') == 'completed':
                return await self._select(path,state,task,'reapi_grok',task_id)
            if task.get('status') == 'failed':
                code = str((task.get('error') or {}).get('code') or 'unknown')
                state['grok_terminal'] = {'status':'failed','code':code}
                if code in {'80006','80007'} or code.startswith('2'):
                    state['blocked'] = True
                await self._save(path,state)
                raise SeedVideoFailed('Grok gift fallback failed')
            if time.monotonic()-started_run > 300:
                raise SeedVideoDeferred('Accepted Grok gift still processing')
            await asyncio.sleep(self.poll_seconds)

    async def _run(self, job, submit_primary, path):
        state = await self._read(path,job.video_id)
        if saved := state.get('selected'):
            return ReAPIVideoResult(saved['task_id'],saved['video_url'],saved['credits'])
        if state.get('blocked'): raise SeedVideoFailed('Video rejected; no provider fallback')
        if state.get('grok_claimed_at') or state.get('grok_task_id'):
            return await self._grok(job,path,state)
        if (state.get('primary_terminal') == {'status':'failed','code':'80003'}
                and not state.get('fallback_claimed_at')):
            return await self._grok(job,path,state)
        if not state.get('primary_started_at'):
            # Existing accepted jobs retain the real submission age after restart.
            try:started = await self.pipeline.db.animation_gift_video_started_at(job.video_id)
            except Exception as exc:raise SeedVideoDeferred('Video submission timestamp unavailable') from exc
            state['primary_started_at'] = started or int(time.time())
            if job.provider_task_id: state['primary_task_id'] = job.provider_task_id
            await self._save(path,state)
        if not state.get('primary_task_id') and not state.get('primary_error'):
            try: primary_id = job.provider_task_id or await submit_primary()
            except Exception as exc:
                # A preexisting durable claim with no ID is genuinely ambiguous,
                # not permission to replay the primary request.
                ambiguous = type(exc).__name__ == 'GiftSubmissionUncertain'
                if not technical_error(exc) and not ambiguous: raise
                state['primary_error'] = 'submission_uncertain' if ambiguous else 'technical_submission_error'
                await self._save(path,state)
            else:
                state['primary_task_id'] = primary_id
                await self._save(path,state)
        started_run = time.monotonic()
        while True:
            primary = state.get('primary_task_id')
            reason = state.get('primary_error')
            primary_live = bool(primary and not state.get('primary_terminal'))
            if primary_live:
                try:
                    remaining = state['primary_started_at'] + self.timeout_seconds - time.time()
                    timeout = min(15, max(0.25, remaining)) if not state.get('fallback_claimed_at') else 15
                    task = await self._primary(primary,timeout)
                    if task.get('status') == 'failed':
                        error = task.get('error') or {}
                        code = str(error.get('code') or 'unknown')
                        state['primary_terminal'] = {'status':'failed','code':code}
                        if not technical_error(ReAPIError(200,code,'')):
                            state['blocked'] = True
                            await self._save(path,state)
                            raise SeedVideoFailed('Primary video rejected; fallback disabled')
                        reason = state['primary_error'] = 'terminal_'+code
                        await self._save(path,state)
                        primary_live = False
                    elif task.get('status') == 'completed':
                        try:
                            return await self._select(path,state,task,'reapi',primary)
                        except SeedVideoDeferred:
                            state['primary_terminal'] = {'status':'invalid_result'}
                            reason = state['primary_error'] = 'invalid_primary_result'
                            primary_live = False
                            await self._save(path,state)
                    elif task.get('status') not in {'pending','queued','processing'}:
                        reason = 'unknown_primary_status'
                except (ReAPIError,aiohttp.ClientError,asyncio.TimeoutError) as exc:
                    if not technical_error(exc): raise
                    reason = 'primary_poll_error'
            if (state.get('primary_terminal') == {'status':'failed','code':'80003'}
                    and not state.get('fallback_claimed_at')):
                return await self._grok(job,path,state)
            if not reason and time.time()-state['primary_started_at'] >= self.timeout_seconds:
                reason = 'primary_timeout_240s'
            if reason and not state.get('fallback_claimed_at'):
                # Get ONLY the saved, safety-approved cartoon portrait. Its native
                # checker remains required; user original is never sent instead.
                portrait_url = await self.pipeline.portrait(job)
                from .animation_gift import GIFT_VIDEO_PROMPT
                async def submit_and_save():
                    state['fallback_claimed_at'] = int(time.time())
                    state['fallback_reason'] = reason
                    await self._save(path,state)  # durable BEFORE billable POST
                    log.warning('Gift video fallback started video=%s reason=%s',job.video_id,reason)
                    try: task_id = await self.client.submit(portrait_url,GIFT_VIDEO_PROMPT)
                    except SeedRouterError as exc:
                        if exc.status in {400,401,402,403,404,413,422,429}:
                            state['fallback_terminal'] = {'status':'rejected','code':exc.code}
                            await self._save(path,state)
                            return
                        state['fallback_uncertain'] = True
                        await self._save(path,state)
                        raise SeedVideoUncertain('Secondary submission has no confirmed ID') from exc
                    # Retain an accepted ID through cancellation and transient disk
                    # errors; never replace it by a new POST.
                    state['fallback_task_id'] = task_id
                    while True:
                        try: await self._save(path,state);break
                        except OSError:
                            log.error('Retaining accepted secondary video ID video=%s',job.video_id)
                            await asyncio.sleep(5)
                owner=asyncio.create_task(submit_and_save(),name='seed-video-submit-'+job.video_id)
                try: await asyncio.shield(owner)
                except asyncio.CancelledError:
                    await wait_uninterrupted(owner)
                    raise
            secondary = state.get('fallback_task_id')
            if secondary and not state.get('fallback_terminal'):
                try:
                    task = await self.client.get(secondary)
                    if task.get('status') == 'completed':
                        return await self._select(path,state,task,'seedrouter',secondary)
                    if task.get('status') == 'failed':
                        code=str((task.get('error') or {}).get('code') or 'unknown')
                        state['fallback_terminal']={'status':'failed','code':code}
                        if code == '60001': state['blocked']=True
                        await self._save(path,state)
                except SeedRouterError:
                    # A polling failure never recreates an accepted task.
                    raise SeedVideoDeferred('Secondary polling unavailable')
            if state.get('blocked'): raise SeedVideoFailed('Video rejected by provider safety')
            if state.get('fallback_claimed_at') and not secondary and not state.get('fallback_terminal'):
                raise SeedVideoUncertain('Secondary submission has no confirmed ID')
            if state.get('fallback_terminal') and not primary_live:
                raise SeedVideoFailed('Both video providers failed')
            if time.monotonic()-started_run > 300:
                raise SeedVideoDeferred('Accepted video still processing')
            await asyncio.sleep(self.poll_seconds)
