"""Normalize alternate still-image formats returned by the image provider."""
from io import BytesIO
from PIL import Image, ImageOps, UnidentifiedImageError

PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'


def normalize_provider_image(data: bytes, *, max_bytes=40*1024*1024, max_pixels=16_000_000) -> bytes:
    if len(data) > max_bytes:
        raise ValueError('Provider image exceeds the byte limit')
    if data.startswith(PNG_SIGNATURE):
        return data  # Preserve the native PNG result exactly.
    jpeg = data.startswith(b'\xff\xd8\xff')
    webp = data.startswith(b'RIFF') and data[8:12] == b'WEBP'
    if not (jpeg or webp):
        raise ValueError('Unsupported provider image format')
    try:
        with Image.open(BytesIO(data), formats=('JPEG', 'WEBP')) as source:
            if source.width * source.height > max_pixels:
                raise ValueError('Provider image exceeds the pixel limit')
            if getattr(source, 'is_animated', False):
                raise ValueError('Animated provider output is unsupported')
            source.load()
            oriented = ImageOps.exif_transpose(source)
            converted = oriented.convert('RGBA' if 'A' in oriented.getbands() else 'RGB')
            output = BytesIO()
            converted.save(output, format='PNG')
            normalized = output.getvalue()
        if len(normalized) > max_bytes:
            raise ValueError('Normalized provider image exceeds the byte limit')
        return normalized
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
        raise ValueError('Invalid provider image data') from None
