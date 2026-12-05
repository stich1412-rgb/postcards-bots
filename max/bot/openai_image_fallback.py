"""One durable OpenAI reserve attempt per native image action, never POST replay."""
from __future__ import annotations
import asyncio
import base64
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import time

import aiohttp

from .openai_endpoint import openai_endpoint
from .openai_images import OpenAIImageError
from .independent_moderation import IndependentSourceReview
from .delivery_receipts import (receipt_io, persist_uncertain_delivery_receipt,
    persist_ready_result, clear_completed_delivery_receipt, load_ready_images, delivery_receipt_exists,
    OPENAI_RESERVE_PENDING, OPENAI_RESERVE_REJECTED_STATUSES)
from .generation_recovery import persist_failure_intent, wait_uninterrupted

log = logging.getLogger(__name__)

class ImageFallbackUncertain(OpenAIImageError): pass

@dataclass(frozen=True)
class ImageRequest:
    kind: str
    job_id: str
    user_id: int
    caption: str = '🎉 **Ваша авторская открытка готова!**'

IMAGE_REQUEST: ContextVar[ImageRequest | None] = ContextVar('image_fallback_request', default=None)


def _atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp=path.with_suffix(path.suffix+'.tmp')
    with temp.open('wb') as f:
        os.fchmod(f.fileno(),0o600);f.write(data);f.flush();os.fsync(f.fileno())
    temp.replace(path)
    fd=os.open(path.parent,os.O_RDONLY)
    try:os.fsync(fd)
    finally:os.close(fd)


def _read(path):
    return json.loads(path.read_text()) if path.exists() else None


def _claim(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'wb') as f:
        f.write(json.dumps(payload).encode());f.flush();os.fsync(f.fileno())
    fd=os.open(path.parent,os.O_RDONLY)
    try:os.fsync(fd)
    finally:os.close(fd)


class OpenAIImageFallback:
    MODEL='gpt-image-2.5-sunburst'
    QUALITY='low'
    MAX_RESPONSE=58*1024*1024

    def __init__(self, db, api_key, session, normalize):
        self.db,self._key,self.session,self.normalize=db,api_key,session,normalize
        self.review=IndependentSourceReview(api_key,session)
        self.root=Path(db.path).parent/'openai_image_fallback'
        self._slots=asyncio.Semaphore(4)
        self._rate_lock=asyncio.Lock();self._next_start=0.0
        self._locks={}
        self.enabled_at=None

    async def initialize(self):
        path=self.root/'activation.json'
        try:await receipt_io(_claim,path,{'enabled_at':int(time.time())})
        except FileExistsError:pass
        self.enabled_at=(await receipt_io(_read,path))['enabled_at']

    def folder(self,ctx):
        if ctx.kind not in {'image','gift','draft'} or not re.fullmatch(r'[a-f0-9]{32}',ctx.job_id):
            raise ValueError('Invalid image fallback owner')
        return self.root/(ctx.kind+'-'+ctx.job_id)

    def has_attempt(self,ctx=None):
        ctx=ctx or IMAGE_REQUEST.get()
        return ctx is not None and (self.folder(ctx)/'attempt.json').exists()

    @staticmethod
    def eligible(error):
        text=str(error)
        if re.fullmatch(r'reAPI POST HTTP (?:401|402|404)', text):
            return 'technical'
        # Only confirmed provider refusals need an independent source decision.
        if re.search(r'(?:code[= ]|code: ?)(80006|80007)\b',text):return 'content_refusal'
        if re.search(r'(?:code[= ]|code: ?)(80001|80002|80003|80004|80005|80009)\b',text):return 'technical'
        if (re.search(r'reAPI (?:POST|GET) HTTP (?:408|429|5\d\d)\b',text)
            or any(s in text for s in ('transport or response error','image task timed out',
                'did not return a valid task ID','Invalid reAPI response','Invalid reAPI task status',
                'completed task has wrong image count','reAPI output HTTP','reAPI output download failed',
                'reAPI returned an invalid image','Gift image polling unavailable',
                'Gift image provider response not confirmed','Gift image provider id absent'))):
            return 'technical'
        return None

    @staticmethod
    def output_size(ratio):
        if ratio is None:return 'auto'
        if ratio=='1:1':return '1024x1024'
        a,b=map(int,ratio.split(':'))
        if a>b:return f'1536x{max(512,round(1536*b/a/16)*16)}'
        return f'{max(512,round(1536*a/b/16)*16)}x1536'

    async def _save(self,path,data):
        await receipt_io(_atomic,path,json.dumps(data,sort_keys=True).encode())

    async def _rate(self):
        # 18 starts/minute stays below the lowest paid image tier's 20 IPM.
        async with self._rate_lock:
            now=time.monotonic()
            if self._next_start>now:await asyncio.sleep(self._next_start-now)
            self._next_start=time.monotonic()+60/18

    async def run(self,images,prompt,ratio,source_error,*,ctx=None,primary_task_id=None):
        ctx=ctx or IMAGE_REQUEST.get()
        if ctx is None:raise OpenAIImageError('Image reserve requires a durable native owner')
        if len(images)>9 or sum(len(b) for b,_ in images)>11_000_000 or any(
            not b or m not in {'image/png','image/jpeg','image/webp'} for b,m in images):
            raise OpenAIImageError('Invalid image reserve sources')
        if not isinstance(prompt,str) or not prompt.strip():raise OpenAIImageError('Invalid image reserve prompt')
        folder=self.folder(ctx)
        fingerprint=hashlib.sha256(json.dumps([prompt,ratio],ensure_ascii=False).encode())
        for data,mime in images:
            fingerprint.update(mime.encode());fingerprint.update(len(data).to_bytes(8,'big'));fingerprint.update(data)
        digest=fingerprint.hexdigest()
        lock=self._locks.setdefault((ctx.kind,ctx.job_id),asyncio.Lock())
        async with lock:
            try:
                saved=await receipt_io(_read,folder/'attempt.json')
            except (ValueError,OSError) as exc:
                raise ImageFallbackUncertain('OpenAI reserve journal unreadable; no replay') from exc
            if saved:
                if saved.get('fingerprint')!=digest:raise ImageFallbackUncertain('OpenAI reserve input mismatch; no replay')
                if saved.get('state')=='ready':
                    if ctx.kind=='image':
                        return (await receipt_io(load_ready_images,self.db.path,ctx.job_id))[0]
                    data=await receipt_io((folder/'result.png').read_bytes)
                    if hashlib.sha256(data).hexdigest()!=saved['sha256']:raise ImageFallbackUncertain('OpenAI reserve checksum mismatch')
                    return data
                if saved.get('state') in {'failed','blocked'}:raise OpenAIImageError('OpenAI reserve already rejected; no replay')
                raise ImageFallbackUncertain('OpenAI reserve response not confirmed; no POST replay')
            if ctx.kind=='image' and delivery_receipt_exists(self.db.path,'image',ctx.job_id):
                raise ImageFallbackUncertain('Existing native delivery evidence; image reserve not submitted')
            reason=self.eligible(source_error)
            if reason is None:raise OpenAIImageError('Primary image error is not eligible for reserve')
            decision=None
            if reason=='content_refusal':
                decision=await self.review.check(images,prompt)
                if decision.blocked:
                    await self._save(folder/'decision.json',{'blocked':True,'categories':decision.categories,'model':self.review.MODEL,'fingerprint':digest})
                    raise OpenAIImageError('Independent source moderation rejected image reserve')
            async with self._slots:
                await self._rate()
                # Everything from durable claim through saving output has one
                # owner, including cancellation. A lost reply never re-POSTs.
                task=asyncio.create_task(self._submit(ctx,folder,images,prompt,ratio,digest,reason,primary_task_id,decision))
                try:return await asyncio.shield(task)
                except asyncio.CancelledError:
                    try:await wait_uninterrupted(task)
                    except Exception:pass
                    raise

    async def _submit(self,ctx,folder,images,prompt,ratio,digest,reason,primary_task_id,decision):
        journal={'version':1,'state':'submitting','fingerprint':digest,'provider':'openai','model':self.MODEL,
            'quality':self.QUALITY,'size':self.output_size(ratio),'reason':reason,'primary_task_id':primary_task_id,
            'started_at':int(time.time()),'source_review':('approved:'+self.review.MODEL if decision is not None else 'not_required')}
        try:await receipt_io(_claim,folder/'attempt.json',journal)
        except FileExistsError as exc:raise ImageFallbackUncertain('OpenAI reserve already claimed; no replay') from exc
        if ctx.kind=='image':
            # Startup sees this before interrupted-job refunds. Replaced with a
            # native READY receipt only after complete output is durably saved.
            await receipt_io(persist_uncertain_delivery_receipt,self.db.path,'image',ctx.job_id,
                OPENAI_RESERVE_PENDING,delivery_status="submitting",user_id=ctx.user_id,caption=ctx.caption)
        size=self.output_size(ratio)
        fields={'model':self.MODEL,'prompt':prompt,'quality':journal['quality'],'size':size,'n':'1','output_format':'png'}
        kwargs={}
        if images:
            form=aiohttp.FormData()
            for k,v in fields.items():form.add_field(k,v)
            for i,(data,mime) in enumerate(images):
                ext={'image/png':'png','image/jpeg':'jpg','image/webp':'webp'}[mime]
                form.add_field('image[]' if len(images)>1 else 'image',data,filename=f'reference-{i+1}.{ext}',content_type=mime)
            kwargs['data']=form;resource='images/edits'
        else:
            fields['n']=1;kwargs['json']=fields;resource='images/generations'
        started=time.monotonic()
        try:
            async with self.session.post(openai_endpoint(resource),headers={'Authorization':'Bearer '+self._key,
                'Host':'api.openai.com'},timeout=aiohttp.ClientTimeout(total=300),allow_redirects=False,**kwargs) as response:
                status=response.status
                if status in OPENAI_RESERVE_REJECTED_STATUSES:
                    journal.update(state='failed',http_status=status)
                    await self._save(folder/'attempt.json',journal)
                    if ctx.kind=='image':
                        await persist_failure_intent(self.db.path, 'image', ctx.job_id,
                                                     f'OpenAI image reserve rejected HTTP {status}')
                        await receipt_io(clear_completed_delivery_receipt,self.db.path,'image',ctx.job_id)
                    raise OpenAIImageError(f'OpenAI image reserve rejected HTTP {status}')
                if status!=200:raise ImageFallbackUncertain(f'OpenAI image reserve HTTP {status}; response not confirmed')
                body=bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    body.extend(chunk)
                    if len(body)>self.MAX_RESPONSE:raise ImageFallbackUncertain('OpenAI image reserve response too large')
                payload=json.loads(body)
            data=payload.get('data')
            if not isinstance(data,list) or len(data)!=1 or not isinstance(data[0],dict) or not isinstance(data[0].get('b64_json'),str):
                raise ImageFallbackUncertain('OpenAI image reserve response has no single confirmed image')
            raw=base64.b64decode(data[0]['b64_json'],validate=True)
            try:result=await asyncio.to_thread(self.normalize,raw)
            except OpenAIImageError as exc:
                raise ImageFallbackUncertain('OpenAI reserve image could not be decoded; no replay') from exc
            # Retain numeric usage only; no prompt/source/private URL in journals.
            usage=payload.get('usage') or {}
            numeric={k:v for k,v in usage.items() if k in {'input_tokens','output_tokens','total_tokens'} and type(v) is int and v>=0}
            journal.update(state='ready',sha256=hashlib.sha256(result).hexdigest(),usage=numeric,
                elapsed_s=round(time.monotonic()-started,3))
            # Persist known accepted output even through a temporary disk error.
            while True:
                try:
                    if ctx.kind=='image':await receipt_io(persist_ready_result,self.db.path,'image',ctx.job_id,user_id=ctx.user_id,caption=ctx.caption,image_bytes=result)
                    else:await receipt_io(_atomic,folder/'result.png',result)
                    await self._save(folder/'attempt.json',journal)
                    break
                except OSError:
                    log.warning('OpenAI reserve ready output save deferred kind=%s id=%s',ctx.kind,ctx.job_id)
                    await asyncio.sleep(3)
            log.info('OpenAI image reserve completed kind=%s id=%s model=%s quality=%s size=%s elapsed_s=%.2f input_tokens=%s output_tokens=%s',
                ctx.kind,ctx.job_id,self.MODEL,self.QUALITY,size,journal['elapsed_s'],numeric.get('input_tokens'),numeric.get('output_tokens'))
            return result
        except OpenAIImageError:raise
        except (aiohttp.ClientError,asyncio.TimeoutError,ValueError,KeyError,TypeError,OSError) as exc:
            raise ImageFallbackUncertain('OpenAI image reserve response not confirmed; no POST replay') from exc

    async def clear_media(self,kind,job_id):
        await receipt_io((self.folder(ImageRequest(kind,job_id,0))/'result.png').unlink,missing_ok=True)
