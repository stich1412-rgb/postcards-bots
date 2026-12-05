"""Executed through stdin in the MAX container; strictly read-only source export."""
import asyncio
import json
import sys

import aiohttp
import psycopg
from psycopg.rows import dict_row

from bot.config import load_settings
from bot.max_client import MaxClient


async def read_source():
    settings = load_settings()
    with psycopg.connect(settings.database_url, row_factory=dict_row) as db:
        db.read_only = True
        rows = db.execute(
            "SELECT code,creator_id,description,image_file,status,channel_message_id,published_at "
            "FROM channel_posts WHERE status='published' ORDER BY published_at,code"
        ).fetchall()
    # A published database row can outlive a deleted channel message. Import
    # only templates that are still visible in the actual ideas channel.
    visible = set()
    async with aiohttp.ClientSession() as session:
        client = MaxClient(settings.max_bot_token, session, request_priority='background')
        cursor = None
        for _ in range(1000):
            params = {'chat_id': -79114120032476, 'count': 100}
            if cursor is not None:
                params['from'] = cursor
            response = await client._request('GET', '/messages', params=params)
            messages = response.get('messages') or []
            if not messages:
                break
            visible.update((message.get('body') or {}).get('mid') for message in messages)
            if len(messages) < 100:
                break
            next_cursor = min(int(m.get('timestamp') or 0) for m in messages) - 1
            if cursor is not None and next_cursor >= cursor:
                raise RuntimeError('Source pagination did not advance')
            cursor = next_cursor
        else:
            raise RuntimeError('Source history exceeds safety limit')
    print(json.dumps([dict(row) for row in rows if row['channel_message_id'] in visible]))


if __name__ == '__main__':
    try:
        asyncio.run(read_source())
    except Exception as exc:
        # Keep API URLs, tokens, source descriptions and credentials out of logs.
        print(type(exc).__name__, file=sys.stderr)
        sys.exit(1)
