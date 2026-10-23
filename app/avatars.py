"""Profile picture processing and storage.

Uploads are decoded with Pillow, EXIF-rotated, centre-cropped to a square and
saved as a 256x256 WebP. Storage is local disk (AVATAR_DIR, default
/app/data/avatars, served at /avatars/<name>) or S3-compatible object storage
when S3_BUCKET is set (boto3 required).
"""
from __future__ import annotations

import hashlib
import io
import logging
import re
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from app.config import get_settings

log = logging.getLogger("collab.accounts.avatars")
Image.MAX_IMAGE_PIXELS = 40_000_000  # refuse decompression bombs
SIZE = 256
NAME_RE = re.compile(r"^[a-f0-9-]{36}-[a-f0-9]{12}\.webp$")


class AvatarError(ValueError):
    pass


def process(data: bytes) -> bytes:
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as e:
        raise AvatarError("That file isn't an image we can read (use JPG, PNG, WebP or GIF).") from e
    im = ImageOps.exif_transpose(im)
    if getattr(im, "is_animated", False):
        im.seek(0)
    im = im.convert("RGBA") if im.mode in ("RGBA", "LA", "P") else im.convert("RGB")
    im = ImageOps.fit(im, (SIZE, SIZE), Image.LANCZOS, centering=(0.5, 0.42))
    out = io.BytesIO()
    im.save(out, "WEBP", quality=86, method=6)
    return out.getvalue()


def _s3():
    s = get_settings()
    import boto3  # optional dependency, only needed when S3_BUCKET is set
    return boto3.client(
        "s3",
        endpoint_url=s.s3_endpoint or None,
        region_name=s.s3_region or None,
        aws_access_key_id=s.s3_access_key or None,
        aws_secret_access_key=s.s3_secret_key or None,
    )


def local_dir() -> Path:
    p = Path(get_settings().avatar_dir)
    p.mkdir(parents=True, exist_ok=True)
    return p


def save(user_id: str, webp: bytes, base_url: str) -> str:
    """Store the processed image and return its public URL."""
    s = get_settings()
    name = f"{user_id}-{hashlib.sha256(webp).hexdigest()[:12]}.webp"
    if s.s3_bucket:
        key = f"{s.s3_prefix.strip('/')}/{name}".lstrip("/")
        _s3().put_object(Bucket=s.s3_bucket, Key=key, Body=webp, ContentType="image/webp",
                         CacheControl="public, max-age=31536000, immutable")
        if s.s3_public_url:
            return f"{s.s3_public_url.rstrip('/')}/{key}"
        return f"{(s.s3_endpoint or 'https://s3.amazonaws.com').rstrip('/')}/{s.s3_bucket}/{key}"
    (local_dir() / name).write_bytes(webp)
    base = (s.avatar_base_url or base_url).rstrip("/")
    return f"{base}/avatars/{name}"


def delete(url: str | None, user_id: str) -> None:
    """Best-effort removal of a previous avatar we stored (never touches external URLs)."""
    if not url:
        return
    name = url.rsplit("/", 1)[-1].split("?")[0]
    if not NAME_RE.match(name) or not name.startswith(user_id):
        return
    s = get_settings()
    try:
        if s.s3_bucket:
            key = f"{s.s3_prefix.strip('/')}/{name}".lstrip("/")
            _s3().delete_object(Bucket=s.s3_bucket, Key=key)
        else:
            (local_dir() / name).unlink(missing_ok=True)
    except Exception as e:  # pragma: no cover
        log.warning("could not delete old avatar %s: %s", name, e)
