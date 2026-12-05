"""Export only requested PNG files from the published-template media directory."""
import json
from pathlib import Path
import re
import sys
import tarfile

root = Path('/opt/max-postcard-bot/data/channel_posts').resolve()
raw = sys.stdin.buffer.read(10000)
names = json.loads(raw)
if not isinstance(names, list) or not 0 < len(names) <= 32:
    raise SystemExit(2)
if any(not isinstance(name, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,140}\.png', name) for name in names):
    raise SystemExit(2)
with tarfile.open(fileobj=sys.stdout.buffer, mode='w|') as archive:
    for name in sorted(set(names)):
        path = root / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 12 * 1024 * 1024:
            continue
        archive.add(path, arcname=name, recursive=False)
