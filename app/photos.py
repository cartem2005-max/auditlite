"""Приём фото: проверяем по содержимому, поворачиваем как снято, стираем геометку, уменьшаем."""
import io
import secrets
import sqlite3

from PIL import Image, ImageOps, UnidentifiedImageError
from pillow_heif import register_heif_opener

from . import config
from .db import insert, utcnow

register_heif_opener()  # айфон снимает в HEIC
Image.MAX_IMAGE_PIXELS = 60_000_000
LONG_SIDE = 2000


class PhotoError(ValueError):
    """Фото не подошло, текст показываем человеку."""


def save(con: sqlite3.Connection, company_id: int, data: bytes, *, audit_item_id: int | None = None,
         task_id: int | None = None) -> int:
    if not data:
        raise PhotoError("Фото пустое, снимите ещё раз")
    if len(data) > config.MAX_PHOTO_BYTES:
        raise PhotoError("Фото больше 10 МБ")
    try:
        image = Image.open(io.BytesIO(data))
        image = ImageOps.exif_transpose(image).convert("RGB")
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as error:
        raise PhotoError("Это не похоже на фото") from error
    image.thumbnail((LONG_SIDE, LONG_SIDE))
    name = secrets.token_hex(16) + ".jpg"
    image.save(config.DATA_DIR / "photos" / name, "JPEG", quality=88)
    return insert(con, "photos", company_id=company_id, filename=name, audit_item_id=audit_item_id,
                  task_id=task_id, created_at=utcnow())
