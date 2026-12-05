"""Bounded lossless removal of all audio before a generated video reaches MAX."""
import asyncio
import json
import tempfile
from pathlib import Path

async def _command(*args: str) -> bytes:
    proc = await asyncio.create_subprocess_exec(
        *args, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=90)
    except BaseException:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
        raise
    if proc.returncode != 0:
        raise RuntimeError('Silent video conversion or verification failed')
    return out

async def remove_audio(path: Path) -> None:
    with tempfile.NamedTemporaryFile(prefix=path.name+'.silent-', suffix='.mp4',
                                     dir=path.parent, delete=False) as tmp:
        target = Path(tmp.name)
    try:
        await _command('ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', str(path),
                       '-map', '0:v:0', '-c:v', 'copy', '-an', '-sn', '-dn',
                       '-movflags', '+faststart', str(target))
        streams = json.loads(await _command(
            'ffprobe', '-v', 'error', '-show_entries', 'stream=codec_type',
            '-of', 'json', str(target),
        )).get('streams', [])
        if not streams or any(s.get('codec_type') != 'video' for s in streams):
            raise RuntimeError('Silent video contains unexpected tracks')
        target.replace(path)
    finally:
        target.unlink(missing_ok=True)
