"""Durable delivery and refund facts, independent of the accounting database.

Only identifiers, timestamps and technical codes; never prompts, images or URLs.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path


class GenerationReceipts:
    def __init__(self, database_path: Path):
        self.directory = database_path.parent / f"{database_path.name}.deliveries"

    def _path(self, generation_id: str) -> Path:
        digest = hashlib.sha256(generation_id.encode()).hexdigest()
        return self.directory / f"{digest}.json"

    def save(self, generation_id: str, *, delivered_at: int,
             free_reminder_due_at: int, state: str = 'accepted') -> None:
        if state not in {'intent', 'accepted'}:
            raise ValueError("Invalid generation delivery state")
        self._save(generation_id, {
            "generation_id": generation_id, "delivered_at": delivered_at,
            "state": state, "free_reminder_due_at": free_reminder_due_at,
        })

    def save_failure(self, generation_id: str, *, failed_at: int,
                     error_code: str) -> bool:
        # Failure receipts contain a bounded technical code, never the provider's
        # exception text (which may include a prompt or signed reference URL).
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,79}', error_code):
            raise ValueError("Invalid generation failure code")
        previous = self.get(generation_id)
        if previous is not None:
            # Only positive delivery evidence may settle an uncertain send.
            # A concurrent refund request must not overwrite it.
            return previous.get('state') == 'refund'
        self._save(generation_id, {
            "generation_id": generation_id, "failed_at": failed_at,
            "state": "refund", "error_code": error_code,
        })
        return True

    def _save(self, generation_id: str, payload: dict) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".receipt-", dir=self.directory)
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(payload, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self._path(generation_id))
            self._sync_directory()
        finally:
            Path(temporary).unlink(missing_ok=True)

    def _sync_directory(self) -> None:
        fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def get(self, generation_id: str) -> dict | None:
        path = self._path(generation_id)
        try:
            receipt = json.loads(path.read_text())
        except FileNotFoundError:
            return None
        if receipt.get("generation_id") != generation_id:
            raise ValueError("Invalid generation delivery receipt")
        if receipt.get('state', 'accepted') not in {'intent', 'accepted', 'refund'}:
            raise ValueError("Invalid generation delivery state")
        if receipt.get('state') == 'refund' and not re.fullmatch(
                r'[A-Za-z][A-Za-z0-9_]{0,79}', str(receipt.get('error_code', ''))):
            raise ValueError("Invalid generation failure code")
        return receipt

    def pending(self) -> list[dict]:
        # Invalid receipts must stop recovery rather than permit a false refund.
        receipts = []
        for path in sorted(self.directory.glob("*.json")):
            try:
                receipt = json.loads(path.read_text())
            except FileNotFoundError:
                # A completed operation may remove its receipt while health
                # reads the directory in a background thread.
                continue
            if self._path(receipt["generation_id"]) != path:
                raise ValueError("Invalid generation delivery receipt")
            if receipt.get('state', 'accepted') not in {'intent', 'accepted', 'refund'}:
                raise ValueError("Invalid generation delivery state")
            if receipt.get('state') == 'refund' and not re.fullmatch(
                    r'[A-Za-z][A-Za-z0-9_]{0,79}', str(receipt.get('error_code', ''))):
                raise ValueError("Invalid generation failure code")
            receipts.append(receipt)
        return receipts

    def discard(self, generation_id: str) -> None:
        path = self._path(generation_id)
        if path.exists():
            path.unlink()
            self._sync_directory()
