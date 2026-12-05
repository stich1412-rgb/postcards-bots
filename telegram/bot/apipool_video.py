"""Second Muse Video reserve; durable ordered chain for NEW sponsored gifts only."""
from __future__ import annotations
import asyncio
import logging
import time

import aiohttp

from .seedrouter_video import (SeedRouterVideoClient,SeedRouterError,GiftVideoFallback,
    SeedVideoDeferred,SeedVideoUncertain,SeedVideoFailed,ID,technical_error)
from .reapi_video import ReAPIError,ReAPIVideoResult
from .generation_recovery import wait_uninterrupted

log=logging.getLogger(__name__)


def safety_code(code):
    value=str(code).lower()
    return value in {'60001','80006','80007','content_policy_violation','safety_violation',
        'moderation_blocked','content_filter','content_policy_rejected'} or any(
        word in value for word in ('safety','moderation','content_policy','nsfw'))


class APIPoolVideoClient(SeedRouterVideoClient):
    BASE_URL='https://app.apipool.dev/v1'

    async def request(self,method,path,payload=None):
        try:
            await self.limiter.acquire()
            async with self.session.request(method,self.BASE_URL+path,
                headers={'Authorization':'Bearer '+self.key,'Content-Type':'application/json'},
                json=payload,allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=40 if method=='POST' else 15)) as response:
                try:data=await response.json(content_type=None)
                except Exception:raise SeedRouterError(response.status,'invalid_json')
                if not isinstance(data,dict):raise SeedRouterError(response.status,'invalid_json')
                if response.status>=300:
                    error=data.get('error');error=error if isinstance(error,dict) else {}
                    code=str(error.get('code') or 'unknown')
                    if self._safety_message(error):code='content_policy_violation'
                    raise SeedRouterError(response.status,code)
                return data
        except (aiohttp.ClientError,asyncio.TimeoutError) as exc:
            raise SeedRouterError(0,'network_error') from exc

    @staticmethod
    def _safety_message(error):
        message=str(error.get('message') or '').lower()
        return safety_code(error.get('code')) or any(word in message for word in (
            'content policy','safety policy','safety filter','moderation rejected','unsafe content','nsfw'))

    async def submit(self,image_url,prompt):
        data=await self.request('POST','/videos/generations',{
            'model':'muse-video-ext','image_urls':[image_url],'prompt':prompt,
            'duration':10,'resolution':'720p','size':'9:16','audio':True,'n':1})
        task_id=data.get('id')
        if not isinstance(task_id,str) or not ID.fullmatch(task_id):
            raise SeedRouterError(200,'missing_task_id')
        return task_id

    async def get(self,task_id):
        task=await super().get(task_id)
        error=task.get('error')
        if task.get('status')=='failed' and isinstance(error,dict) and self._safety_message(error):
            task=dict(task,error={'code':'content_policy_violation'})
        if task.get('status') in {'submitted','meter_pending','submission_unknown'}:
            task=dict(task,status='processing')
        if task.get('status')=='completed':
            data=task.get('data')
            urls=[i.get('url') for i in data if isinstance(i,dict)] if isinstance(data,list) else []
            if len(urls)!=1 or not isinstance(urls[0],str):
                raise SeedRouterError(200,'invalid_result')
            task=dict(task,output={'video_urls':urls})
        return task


class GiftVideoChain(GiftVideoFallback):
    """reAPI -> SeedRouter -> APIPool -> Grok; one claim per provider.

    A late earlier result wins until a result is selected. Subsequent results are
    never sent a second time. Ambiguous POSTs stay recorded and are not replayed;
    an explicitly authorized distinct reserve may run, with possible provider cost.
    Existing journals retain their previous route and all accepted task IDs.
    """
    def __init__(self,pipeline,client,apipool):
        super().__init__(pipeline,client);self.apipool=apipool

    async def _run(self,job,submit_primary,path):
        state=await self._read(path,job.video_id)
        activation=getattr(getattr(getattr(self.pipeline,'images',None),'fallback',None),'enabled_at',None)
        if not path.exists() and activation is not None and getattr(job,'created_at',0)>=activation:
            state.update(chain_version=2,stages={})
            await self._save(path,state)
        if state.get('chain_version')!=2:
            return await super()._run(job,submit_primary,path)
        if saved:=state.get('selected'):
            return ReAPIVideoResult(saved['task_id'],saved['video_url'],saved['credits'])
        if state.get('blocked'):raise SeedVideoFailed('Video rejected; reserve disabled')
        stages=state.setdefault('stages',{})
        if 'reapi' not in stages:
            try:started=await self.pipeline.db.animation_gift_video_started_at(job.video_id)
            except Exception as exc:raise SeedVideoDeferred('Primary video timestamp unavailable') from exc
            stages['reapi']={'started_at':started or int(time.time())}
            # Native submit_primary owns its own durable reservation/ID journal.
            # Saving this claim first means restart can only inspect that native
            # state, never blindly issue another primary POST.
            await self._save(path,state)
            try:task_id=job.provider_task_id or await submit_primary()
            except Exception as exc:
                ambiguous=type(exc).__name__=='GiftSubmissionUncertain'
                if not technical_error(exc) and not ambiguous:raise
                stages['reapi']['uncertain']=True
            else:
                stages['reapi']['task_id']=task_id;state['primary_task_id']=task_id
            state['primary_started_at']=stages['reapi']['started_at']
            await self._save(path,state)
        elif not stages['reapi'].get('task_id'):
            # Resume native accepted ID if the process stopped between native
            # persistence and the chain journal save. Never call submit again.
            task_id=job.provider_task_id
            if task_id:
                stages['reapi']['task_id']=task_id;state['primary_task_id']=task_id;await self._save(path,state)
            else:stages['reapi']['uncertain']=True
        run_started=time.monotonic()
        while True:
            previous_ready=True
            for name in ('reapi','seedrouter','apipool'):
                stage=stages.get(name)
                if stage is None:
                    if not previous_ready:break
                    await self._submit_stage(job,path,state,name)
                    stage=stages[name]
                if not stage.get('terminal') and stage.get('task_id'):
                    try:
                        if name=='reapi':task=await self._primary(stage['task_id'],15)
                        else:task=await (self.client if name=='seedrouter' else self.apipool).get(stage['task_id'])
                        if task.get('status')=='completed':
                            try:
                                return await self._select(path,state,task,
                                    name if name!='apipool' else 'apipool',stage['task_id'])
                            except SeedVideoDeferred:
                                stage['terminal']={'status':'invalid_result'};await self._save(path,state)
                        elif task.get('status')=='failed':
                            error=task.get('error') or {};code=str(error.get('code') or 'unknown')
                            stage['terminal']={'status':'failed','code':code}
                            if safety_code(code) or (name=='reapi' and not technical_error(ReAPIError(200,code,''))):
                                state['blocked']=True
                            await self._save(path,state)
                    except (ReAPIError,SeedRouterError,aiohttp.ClientError,asyncio.TimeoutError):
                        # GET failure keeps the same accepted ID. A later stage
                        # starts only once this stage's 240-second budget expires.
                        pass
                if state.get('blocked'):raise SeedVideoFailed('Video rejected by provider safety')
                previous_ready=bool(stage.get('terminal') or stage.get('uncertain')
                    or time.time()-stage['started_at']>=self.timeout_seconds)
                if not previous_ready:break
            if previous_ready and 'apipool' in stages:
                state.setdefault('grok_reason','muse_reserves_exhausted')
                return await self._grok(job,path,state)
            if time.monotonic()-run_started>300:
                raise SeedVideoDeferred('Accepted video chain still processing')
            await asyncio.sleep(self.poll_seconds)

    async def _submit_stage(self,job,path,state,name):
        if name not in {'seedrouter','apipool'}:raise ValueError('Invalid reserve stage')
        stages=state['stages']
        if name in stages:return
        portrait=await self.pipeline.portrait(job)
        from .animation_gift import GIFT_VIDEO_PROMPT
        async def owned():
            stage={'started_at':int(time.time())};stages[name]=stage
            await self._save(path,state)  # pre-POST claim is durable
            client=self.client if name=='seedrouter' else self.apipool
            try:task_id=await client.submit(portrait,GIFT_VIDEO_PROMPT)
            except SeedRouterError as exc:
                stage['submission_error']={'status':exc.status,'code':exc.code}
                if safety_code(exc.code):state['blocked']=True
                if exc.status in {400,401,402,403,404,413,422,429}:
                    stage['terminal']={'status':'rejected','code':exc.code}
                else:stage['uncertain']=True
                await self._save(path,state)
                return
            stage['task_id']=task_id
            state['fallback_task_id' if name=='seedrouter' else 'apipool_task_id']=task_id
            while True:
                try:await self._save(path,state);break
                except OSError:
                    log.error('Retaining accepted %s video ID video=%s',name,job.video_id)
                    await asyncio.sleep(5)
            log.info('Gift video reserve submitted provider=%s video=%s task=%s',name,job.video_id,task_id)
        task=asyncio.create_task(owned(),name='gift-'+name+'-'+job.video_id)
        try:await asyncio.shield(task)
        except asyncio.CancelledError:
            await wait_uninterrupted(task)
            raise
