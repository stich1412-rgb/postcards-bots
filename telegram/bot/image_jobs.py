"""Small atomic journal on the persistent bot volume, shared with backup tooling."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets
import time


def atomic_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(path.name + '.' + secrets.token_hex(8) + '.tmp')
    try:
        with temporary.open('xb') as file:
            os.chmod(temporary, 0o600)
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


class ImageJobs:
    def __init__(self, directory: Path):
        self.directory = directory
        self._last_prune = 0.0
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)

    def path(self, generation_id: str, suffix: str = '.json') -> Path:
        if not re.fullmatch(r'[a-f0-9]{32}', generation_id):
            raise ValueError('Invalid image generation ID')
        return self.directory / (generation_id + suffix)

    def get(self, generation_id: str) -> dict | None:
        path = self.path(generation_id)
        return json.loads(path.read_text()) if path.exists() else None

    def update(self, generation_id: str, **values) -> dict:
        record = self.get(generation_id) or {'created_at': time.time()}
        record.update(values, generation_id=generation_id, updated_at=time.time())
        atomic_write(self.path(generation_id), json.dumps(record, ensure_ascii=False).encode())
        return record

    def create(self, generation_id: str, job: dict) -> None:
        if self.get(generation_id) is None:
            self.update(generation_id, phase='prepared', job=job)

    def pending(self) -> list[dict]:
        return [record for path in sorted(self.directory.glob('*.json'))
                if (record := self.get(path.stem))['phase'] not in {'done', 'failed', 'review'}]

    def preserve_ids(self) -> tuple[str, ...]:
        return tuple(r['generation_id'] for r in self.pending())

    def save_result(self, generation_id: str, content: bytes) -> None:
        atomic_write(self.path(generation_id, '.png'), content)
        self.update(generation_id, phase='ready')

    def result(self, generation_id: str) -> bytes:
        return self.path(generation_id, '.png').read_bytes()

    def finish(self, generation_id: str, *, failed: bool = False) -> None:
        record = self.get(generation_id)
        if record is None:
            return
        self.update(generation_id, phase='failed' if failed else 'done',
                    job=None, analysis=None, description=None, input_urls=[])
        self.path(generation_id, '.png').unlink(missing_ok=True)

    def prune(self) -> None:
        if time.time() - self._last_prune < 600:
            return
        self._last_prune = time.time()
        cutoff = time.time() - 30 * 86400
        for path in self.directory.glob('*.json'):
            record = self.get(path.stem)
            if record['phase'] in {'done', 'failed', 'review'} and record['updated_at'] < cutoff:
                path.unlink()
                self.path(path.stem, '.png').unlink(missing_ok=True)
