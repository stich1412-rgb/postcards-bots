from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

from .db import Database
from .max_client import MaxClient
from .texts import THEMES


EXAMPLE_DIRECTORY = Path(__file__).resolve().parent / 'assets' / 'examples'


class ThemeExamples:
    """Only serves fixed packaged images; never calls image generation APIs."""

    def __init__(self, db: Database, max_client: MaxClient):
        self.db = db
        self.max = max_client
        self._tokens: dict[str, str] = {}
        self._locks = {theme: asyncio.Lock() for theme in THEMES}

    async def token(self, theme: str) -> str:
        if theme not in THEMES:
            raise ValueError('Unknown example theme')
        async with self._locks[theme]:
            if theme in self._tokens:
                return self._tokens[theme]
            path = EXAMPLE_DIRECTORY / f'{theme}.png'
            content = await asyncio.to_thread(path.read_bytes)
            # Version by content: unchanged files reuse the persisted MAX upload
            # even after a bot restart; replacements cannot use a stale image.
            asset_key = f'theme-example:{theme}:{hashlib.sha256(content).hexdigest()}'
            token = await self.db.cached_asset_token(asset_key)
            if not token:
                token = await self.max.upload_image(content, path.name)
                await self.db.cache_asset_token(asset_key, token)
            self._tokens[theme] = token
            return token
