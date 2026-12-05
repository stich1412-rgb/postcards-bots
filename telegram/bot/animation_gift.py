"""Durable Sunburst Image -> Muse Video gift. Accepted requests are never recreated."""
from __future__ import annotations
import asyncio
import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path
from urllib.parse import urlsplit
from .reapi_images import ReAPIImageError
from .openai_image_fallback import ImageRequest, ImageFallbackUncertain
from .independent_moderation import IndependentReviewUnavailable
from .reapi_video import ReAPIError
from .content_safety import ContentSafetyError

log=logging.getLogger(__name__)
GIFT_MENU_TEXT = (
    '🎁 **Впервые пробуете оживление фото?**\n\n'
    'У нас подарок: превратим ваше фото в мультяшный образ и оживим его — **совершенно бесплатно!**\n\n'
    'Ваш персонаж сможет улыбнуться, помахать рукой или послать воздушный поцелуй ✨\n\n'
    '📸 **Отправьте одну фотографию — начнём волшебство:**'
)
GIFT_IMAGE_PROMPT = (
    'Transform the person in the reference photo into a clearly cartoonish Pixar-style 3D animated movie character. '
    'Reinterpret the entire face and body as a stylized animated model, not a photographic face with a filter: '
    'expressive slightly enlarged eyes, appealing rounded facial shapes, a slightly larger stylized head, '
    'smooth illustrated skin and sculpted flowing hair. Preserve recognizable personal likeness through the '
    'shape of the eyes and brows, nose, lips, apparent age, hairstyle and color, distinguishing features and skin tone. '
    'Keep the same clothing, accessories, pose and background, rendered consistently as polished stylized 3D animation. '
    'Warm soft cinematic light, rich appealing colors, elegant animation-film look. Make the cartoon transformation '
    'unmistakable while keeping the person recognizable. Vertical portrait. No live action, text, logos or watermarks. '
    'One image, not a collage.'
)
GIFT_VIDEO_PROMPT = (
    'Animate this Pixar-style 3D cartoon portrait. Preserve this exact character identity and design in every frame: '
    'the same facial shapes, eye color, brows, nose, lips, apparent age, hairstyle and color, clothing, accessories, '
    'proportions and background. Keep the whole clip consistently stylized 3D animation; never transform into a real '
    'person, replace the character or change the face. The character blinks naturally, gives a small warm smile and '
    'gently waves one hand at the viewer. Minimal smooth movement, locked camera, continuous shot, no zoom, cuts, '
    'added characters or text. Prioritize facial likeness and stable details over motion. Completely silent: no speech, '
    'singing, music, ambient sound, sighs, inhalation, exhalation or breathing sounds; no visible sighing or exaggerated breathing.'
)

class GiftRetryLater(RuntimeError):pass
class GiftSubmissionUncertain(RuntimeError):pass
class GiftGenerationFailed(RuntimeError):pass


def _write(path: Path, body: bytes):
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    temp=path.with_suffix(path.suffix+'.tmp')
    with temp.open('wb') as f:
        os.fchmod(f.fileno(),0o600);f.write(body);f.flush();os.fsync(f.fileno())
    temp.replace(path)
    fd=os.open(path.parent,os.O_RDONLY)
    try:os.fsync(fd)
    finally:os.close(fd)


def _read_json(path):
    return json.loads(path.read_text()) if path.exists() else None


async def _owned(task):
    """A cancellation must not abandon a successful provider response before fsync."""
    try:return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:await asyncio.shield(task)
            except asyncio.CancelledError:continue
            except Exception:break
        if not task.cancelled():
            try:task.result()
            except Exception:pass
        raise


class AnimationGiftPipeline:
    def __init__(self,db,images,video,max_client,safety):
        self.db,self.images,self.video,self.max,self.safety=db,images,video,max_client,safety
        self.root=db.path.parent/'animation_gift_results'
        self._inputs={}
        from .seedrouter_video import GiftVideoFallback
        self.video_fallback = GiftVideoFallback.configured(self)

    def folder(self,video_id):
        if not re.fullmatch(r'[a-f0-9]{32}',video_id):raise ValueError('Invalid gift id')
        return self.root/video_id

    async def _save(self,path,data):
        await asyncio.to_thread(_write,path,json.dumps(data,ensure_ascii=False).encode())

    async def _task_id(self,job,folder):
        journal=await asyncio.to_thread(_read_json,folder/'image-submission.json')
        row=await self.db.animation_gift(job.video_id)
        if row is None:raise GiftGenerationFailed('Gift ownership missing')
        task_id=(journal or {}).get('task_id') or row['image_task_id']
        if task_id:
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,160}',task_id):raise GiftSubmissionUncertain('Invalid saved image id')
            return task_id
        async def submit_and_save():
            if not await self.db.claim_animation_gift_image(job.video_id):
                raise GiftSubmissionUncertain('Gift image submission already claimed without confirmed id')
            await self._save(folder/'image-submission.json',{'submission_started_at':int(time.time())})
            photo,mime=await self.max.download_image(job.photo_url)
            if mime not in {'image/png','image/jpeg','image/webp'} or len(photo)>11_000_000:
                raise GiftGenerationFailed('Gift image requires PNG/JPEG/WebP up to 11 MB')
            url=self.images.store.put(photo,mime)
            self._inputs[job.video_id]=url
            try:
                try:
                    result=await self.images._request_json('POST','/images/generations',payload={
                        'model':'gpt-image-2.5-sunburst-official','prompt':GIFT_IMAGE_PROMPT,'image_urls':[url],
                        'quality':'low','size':'1024x1536','n':1,
                        'output_format':'png','moderation':'auto'})
                except ReAPIImageError as exc:
                    if re.search(r'POST HTTP (400|401|403|404|413|422|429)\b',str(exc)):
                        self.images.store.revoke([url]);self._inputs.pop(job.video_id,None)
                        raise GiftGenerationFailed('Gift image request explicitly rejected') from exc
                    raise GiftSubmissionUncertain('Gift image provider response not confirmed') from exc
                task_id=result.get('id')
                if not isinstance(task_id,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,160}',task_id):
                    raise GiftSubmissionUncertain('Gift image provider id absent')
                while True:
                    try:
                        await self._save(folder/'image-submission.json',{'task_id':task_id})
                        break
                    except OSError:
                        try:
                            await self.db.save_animation_gift_image_task(job.video_id,task_id)
                            return task_id
                        except Exception:
                            log.exception('Accepted gift image id retained id=%s',job.video_id)
                            await asyncio.sleep(5)
                try:await self.db.save_animation_gift_image_task(job.video_id,task_id)
                except Exception:log.warning('Gift image id durable on disk; DB write deferred id=%s',job.video_id)
                return task_id
            finally:
                # Input lives until task completion (or the existing short store
                # TTL for an ambiguous submission); never expose permanent URLs.
                pass
        return await _owned(asyncio.create_task(submit_and_save(),name='gift-image-submit-'+job.video_id))

    async def _primary_portrait(self, job, folder):
        task_id=await self._task_id(job,folder)
        while True:
            try:task=await self.images._request_json('GET','/tasks/'+task_id)
            except ReAPIImageError as exc:raise GiftRetryLater('Gift image polling unavailable') from exc
            status=task.get('status')
            if status=='failed':
                if url:=self._inputs.pop(job.video_id,None):self.images.store.revoke([url])
                code=(task.get('error') or {}).get('code')
                raise GiftGenerationFailed('Gift image failed code='+str(code))
            if status=='completed':
                if url:=self._inputs.pop(job.video_id,None):self.images.store.revoke([url])
                break
            if status not in {'pending','queued','processing'}:raise GiftRetryLater('Gift image status unknown')
            if time.time()-job.created_at>3600:raise GiftSubmissionUncertain('Gift image task unresolved after one hour')
            await asyncio.sleep(5)
        urls=(task.get('output') or {}).get('image_urls') or []
        if len(urls)!=1 or not isinstance(urls[0],str):raise GiftGenerationFailed('Gift image result absent')
        parsed=urlsplit(urls[0])
        if parsed.scheme!='https' or not parsed.netloc or parsed.username or parsed.password:
            raise GiftGenerationFailed('Gift portrait URL invalid')
        try:portrait=await self.images._download(urls[0])
        except ReAPIImageError as exc:raise GiftRetryLater('Gift portrait download unavailable') from exc
        return portrait, urls[0], (task.get('usage') or {}).get('credits')

    async def portrait(self,job):
        folder=self.folder(job.video_id)
        saved=await asyncio.to_thread(_read_json,folder/'portrait.json')
        path=folder/'portrait.png'
        if saved is None or not path.is_file():
            fallback=getattr(self.images,'fallback',None)
            ctx=ImageRequest('gift',job.video_id,job.user_id)
            reserve_used=False
            try:
                if fallback and fallback.has_attempt(ctx):
                    raise GiftRetryLater('Resume existing image reserve')
                portrait, portrait_url, credits = await self._primary_portrait(job,folder)
            except (GiftGenerationFailed,GiftSubmissionUncertain,GiftRetryLater) as exc:
                eligible=(fallback and fallback.enabled_at is not None and job.created_at>=fallback.enabled_at)
                cause=exc
                reason=None
                while cause is not None:
                    reason=fallback.eligible(cause) if fallback else None
                    if reason:break
                    cause=cause.__cause__
                if not eligible or not (reason or fallback.has_attempt(ctx)):
                    raise
                photo,mime=await self.max.download_image(job.photo_url)
                try:
                    portrait=await fallback.run([(photo,mime)],GIFT_IMAGE_PROMPT,'2:3',cause or exc,ctx=ctx)
                except ImageFallbackUncertain as error:raise GiftSubmissionUncertain(str(error)) from error
                except IndependentReviewUnavailable as error:raise GiftRetryLater(str(error)) from error
                except ReAPIImageError as error:raise GiftGenerationFailed(str(error)) from error
                except Exception as error:
                    from .openai_images import OpenAIImageError
                    if isinstance(error,OpenAIImageError):raise GiftGenerationFailed(str(error)) from error
                    raise
                portrait_url=self.images.store.put(portrait,'image/png')
                credits=None
                reserve_used=True
            await asyncio.to_thread(_write,path,portrait)
            saved={'url':portrait_url,'sha256':hashlib.sha256(portrait).hexdigest(),
                   'credits':credits,'approved':False,'provider':'openai' if reserve_used else 'reapi'}
            await self._save(folder/'portrait.json',saved)
            log.info('Animation gift image completed video=%s provider=%s credits=%s',job.video_id,saved['provider'],saved['credits'])
        await self.db.record_animation_gift_portrait(job.video_id,saved.get('credits'))
        if saved.get('rejected'):raise GiftGenerationFailed('Gift portrait rejected by content check')
        if not saved.get('approved'):
            if self.safety is None:raise GiftRetryLater('Gift output checker unavailable')
            portrait=await asyncio.to_thread(path.read_bytes)
            if hashlib.sha256(portrait).hexdigest()!=saved['sha256']:raise GiftGenerationFailed('Gift portrait checksum mismatch')
            try:decision=await self.safety.check_image(portrait,'image/png')
            except ContentSafetyError as exc:raise GiftRetryLater('Gift portrait review unavailable') from exc
            saved['approved']=not decision.blocked;saved['rejected']=decision.blocked
            await self._save(folder/'portrait.json',saved)
            if decision.blocked:raise GiftGenerationFailed('Gift portrait rejected by content check')
        if saved.get('provider')=='openai':
            # Native private portrait survives restarts; a short-lived URL does not.
            # Republish exact reviewed bytes only, never regenerate the portrait.
            portrait=await asyncio.to_thread(path.read_bytes)
            if hashlib.sha256(portrait).hexdigest()!=saved['sha256']:
                raise GiftGenerationFailed('Gift portrait checksum mismatch')
            old=self._inputs.pop(job.video_id,None)
            if old:self.images.store.revoke([old])
            saved['url']=self.images.store.put(portrait,'image/png')
            self._inputs[job.video_id]=saved['url']
            await self._save(folder/'portrait.json',saved)
        return saved['url']

    async def video_result(self,job,submit_primary):
        from .seedrouter_video import SeedVideoDeferred,SeedVideoUncertain,SeedVideoFailed
        try:
            return await self.video_fallback.run(job,submit_primary)
        except SeedVideoDeferred as exc:raise GiftRetryLater(str(exc)) from exc
        except SeedVideoUncertain as exc:raise GiftSubmissionUncertain(str(exc)) from exc
        except SeedVideoFailed as exc:raise GiftGenerationFailed(str(exc)) from exc
        except OSError as exc:raise GiftRetryLater('Gift video journal temporarily unavailable') from exc

    async def submit_video(self,image_url):
        try:
            result=await self.video._request_json('POST','/videos/generations',json={
                'model':'muse-video','image_urls':[image_url],'prompt':GIFT_VIDEO_PROMPT,
                'duration':10,'resolution':'720p','aspect_ratio':'9:16','audio':True,
            },retry_network=False)
        except ReAPIError as exc:
            if exc.status in {400,401,403,404,413,422,429}:raise GiftGenerationFailed('Gift video request explicitly rejected') from exc
            raise GiftSubmissionUncertain('Gift video provider response not confirmed') from exc
        except (OSError,asyncio.TimeoutError) as exc:raise GiftSubmissionUncertain('Gift video provider response not confirmed') from exc
        task_id=result.get('id') or result.get('task_id')
        if not isinstance(task_id,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,160}',task_id):
            raise GiftSubmissionUncertain('Gift video provider id absent')
        return task_id

    async def cleanup_finished(self):
        for video_id in await self.db.animation_gifts_to_cleanup():
            folder=self.folder(video_id)
            for name in ('portrait.png','portrait.json'):
                await asyncio.to_thread((folder/name).unlink,missing_ok=True)
            if url:=self._inputs.pop(video_id,None):self.images.store.revoke([url])
            if fallback:=getattr(self.images,'fallback',None):await fallback.clear_media('gift',video_id)
            await self.db.mark_animation_gift_cleaned(video_id)
