"""Import published MAX templates into Telegram; invoked by the host timer.

MAX is a read-only source. Stable destination codes and the existing publish
claim prevent duplicate sends. Ambiguous network failures require investigation
instead of automatically repeating a potentially successful Telegram request.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import sys
from pathlib import Path

import aiohttp

from .config import load_settings
from .db import PostgresDatabase
from .max_client import MaxAPIError
from .telegram_client import TelegramClient


CAPTION = 'Повторите этот образ со своим фото!\n\nНажмите кнопку ниже👇'


class TemplateRejected(RuntimeError):
    def __init__(self, status: int):
        self.status = status
        super().__init__(f'Telegram rejected template: HTTP {status}')


def destination_code(source_code: str) -> str:
    if not re.fullmatch(r'[0-9a-f]{16}', source_code):
        raise ValueError('Invalid source code')
    return hashlib.sha256(('max-ideas:' + source_code).encode()).hexdigest()[:16]


def source_image(root: Path, post: dict) -> Path:
    destination_code(post['code'])
    if post['image_file'] != post['code'] + '.png':
        raise ValueError('Invalid source image name')
    path = (root / post['image_file']).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError('Source image missing or outside source directory')
    if not 0 < path.stat().st_size < 10 * 1024 * 1024:
        raise ValueError('Source image exceeds Telegram photo limit')
    return path


class TemplateMirror:
    def __init__(self, db, client, *, source_dir: Path, target_dir: Path,
                 channel_id: int, creator_id: int, username: str,
                 silent_before: int = 0):
        self.db, self.client = db, client
        self.source_dir, self.target_dir = source_dir, target_dir
        self.channel_id, self.creator_id = channel_id, creator_id
        self.username, self.silent_before = username, silent_before

    async def publish(self, post: dict) -> str:
        code = destination_code(post['code'])
        row = await self.db.get_channel_post(code)
        if row is not None:
            if row['description'] != post['description']:
                raise ValueError('Source template changed; review required')
            if row['status'] == 'published':
                if not str(row['channel_message_id']).startswith(f'{self.channel_id}:'):
                    raise ValueError('Template already published to another channel')
                return 'existing'
            if row['status'] == 'publishing':
                await self.db.finish_channel_post_publish(code, None, uncertain=True)
                return 'uncertain'
            if row['status'] == 'uncertain':
                return 'uncertain'

        # Copy the original to Telegram's own durable data volume: recreation
        # remains available even if the source file is subsequently removed.
        image = source_image(self.source_dir, post).read_bytes()
        self.target_dir.mkdir(parents=True, exist_ok=True)
        target = self.target_dir / (code + '.png')
        temporary = target.with_suffix('.tmp')
        temporary.write_bytes(image)
        temporary.replace(target)
        if row is None:
            await self.db.create_channel_post_draft(
                code, self.creator_id, post['description'], target.name,
            )

        form = aiohttp.FormData()
        form.add_field('chat_id', str(self.channel_id))
        form.add_field('caption', CAPTION)
        form.add_field('disable_notification',
                       'true' if post['published_at'] <= self.silent_before else 'false')
        form.add_field('reply_markup', json.dumps({'inline_keyboard': [[{
            'text': 'Создать',
            'url': f'https://t.me/{self.username}?start=post_{code}',
        }]]}))
        form.add_field('photo', image, filename=target.name, content_type='image/png')
        if not await self.db.claim_channel_post_publish(code):
            return 'existing'
        try:
            result = await self.client._call('sendPhoto', form=form, timeout=300)
        except MaxAPIError as exc:
            if 400 <= exc.status < 500:
                # Telegram explicitly rejected this request. Retrying on a later
                # timer tick is safe; stop this batch to respect rate limits.
                await self.db._db().execute(
                    "UPDATE channel_posts SET status='draft' WHERE code=? AND status='publishing'",
                    (code,),
                )
                await self.db._db().commit()
                raise TemplateRejected(exc.status) from None
            await self.db.finish_channel_post_publish(code, None, uncertain=True)
            raise RuntimeError('Telegram response ambiguous; automatic resend blocked') from None
        except Exception:
            await self.db.finish_channel_post_publish(code, None, uncertain=True)
            raise RuntimeError('Telegram delivery ambiguous; automatic resend blocked') from None

        if (result.get('chat') or {}).get('id') != self.channel_id or not result.get('message_id'):
            await self.db.finish_channel_post_publish(code, None, uncertain=True)
            raise RuntimeError('Telegram confirmation invalid; automatic resend blocked')
        mid = f"{self.channel_id}:{result['message_id']}"
        await self.db.finish_channel_post_publish(
            code, mid, channel_url=self.client.message_url(mid),
        )
        return 'sent'


async def run(args) -> int:
    posts = json.load(sys.stdin)
    if not isinstance(posts, list) or any(
        not isinstance(p, dict) or p.get('status') != 'published'
        or not p.get('channel_message_id') or not isinstance(p.get('description'), str)
        or not isinstance(p.get('published_at'), int) for p in posts
    ):
        raise ValueError('Expected published source templates')
    posts.sort(key=lambda p: (p['published_at'], p['code']))
    if len({p['code'] for p in posts}) != len(posts):
        raise ValueError('Duplicate source template codes')
    # Validate every original before changing anything in Telegram.
    for post in posts:
        source_image(args.source_dir, post)
    if args.check:
        print(json.dumps({'source_published': len(posts), 'images_valid': len(posts)}))
        return 0

    settings = load_settings()
    if settings.channel_post_chat_id != args.channel_id:
        raise ValueError('Configured Telegram channel differs from pinned destination')
    if args.creator_id not in settings.admin_ids:
        raise ValueError('Destination owner must be an existing Telegram administrator')
    db = PostgresDatabase(settings.database_path, settings.database_url)
    await db.connect(initialize=False, recover=False)
    try:
        if await db.get_user(args.creator_id) is None:
            raise ValueError('Destination owner is not registered in Telegram')
        async with aiohttp.ClientSession() as session:
            client = TelegramClient(settings.telegram_bot_token, session)
            me = await client.me()
            member = await client._call('getChatMember', {
                'chat_id': args.channel_id, 'user_id': me['id'],
            })
            if member.get('status') != 'administrator' or not member.get('can_post_messages'):
                raise ValueError('Telegram bot lacks channel publishing rights')
            mirror = TemplateMirror(
                db, client, source_dir=args.source_dir, target_dir=args.target_dir,
                channel_id=args.channel_id, creator_id=args.creator_id,
                username=me['username'], silent_before=args.silent_before,
            )
            counts = {'source_published': len(posts), 'sent': 0, 'existing': 0,
                      'uncertain': 0, 'deferred': 0}
            for post in posts:
                if counts['sent'] >= args.limit:
                    break
                try:
                    outcome = await mirror.publish(post)
                except TemplateRejected as exc:
                    if exc.status != 429:
                        raise
                    counts['deferred'] += 1
                    print(json.dumps({'telegram_status': 429, 'action': 'retry next timer cycle'}),
                          flush=True)
                    break
                counts[outcome] += 1
                if outcome == 'sent':
                    print(json.dumps({'sent_source_code': post['code']}), flush=True)
                    await asyncio.sleep(3.2)
            print(json.dumps(counts), flush=True)
            return 2 if counts['uncertain'] else 0
    finally:
        await db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-dir', type=Path, default=Path('/app/max_channel_posts'))
    parser.add_argument('--target-dir', type=Path, default=Path('/app/data/channel_posts'))
    parser.add_argument('--channel-id', type=int, required=True)
    parser.add_argument('--creator-id', type=int, required=True)
    parser.add_argument('--silent-before', type=int, default=0)
    parser.add_argument('--limit', type=int, default=20)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if args.limit < 1:
        parser.error('--limit must be positive')
    try:
        sys.exit(asyncio.run(run(args)))
    except Exception as exc:
        # Exception URLs from aiohttp can contain bot tokens: never log details.
        print(json.dumps({'error': type(exc).__name__,
                          'telegram_status': exc.status if isinstance(exc, TemplateRejected) else None,
                          'action': 'inspect source and destination status'}),
              file=sys.stderr, flush=True)
        sys.exit(1)


if __name__ == '__main__':
    main()
