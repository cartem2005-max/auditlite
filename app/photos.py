"""Приём фото: проверяем по содержимому, поворачиваем как снято, стираем геометку, уменьшаем."""
import io
import secrets
import shutil
import sqlite3
import threading

from PIL import Image, ImageOps, UnidentifiedImageError
from pillow_heif import register_heif_opener

from . import config
from .db import insert, utcnow

register_heif_opener()  # айфон снимает в HEIC
Image.MAX_IMAGE_PIXELS = 60_000_000
LONG_SIDE = 2000
MAX_PIXELS = 50_000_000  # JPEG разворачивается сразу уменьшенным, остальные целиком, поэтому им потолок ниже
FORMATS = ("JPEG", "PNG", "WEBP", "HEIF")
_hands = threading.BoundedSemaphore(2)  # большие фото разбираем не больше двух сразу, иначе кончится память


class PhotoError(ValueError):
    """Фото не подошло, текст показываем человеку."""


def drop(con: sqlite3.Connection, photo_id: int) -> None:
    """Остальное записать не вышло: файл без строки в базе потом никто не найдёт."""
    row = con.execute("SELECT filename FROM photos WHERE id=?", (photo_id,)).fetchone()
    (config.DATA_DIR / "photos" / row["filename"]).unlink(missing_ok=True)


def _small(data: bytes) -> Image.Image:
    try:
        image = Image.open(io.BytesIO(data), formats=FORMATS)
        if image.format in ("JPEG", "MPO"):
            image.draft("RGB", (LONG_SIDE, LONG_SIDE))
        if image.width * image.height > MAX_PIXELS:
            raise PhotoError("Слишком большая картинка, снимите обычной камерой")
        image = ImageOps.exif_transpose(image).convert("RGB")
        image.thumbnail((LONG_SIDE, LONG_SIDE))
    except PhotoError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
        raise PhotoError("Это не похоже на фото") from error
    image.info.clear()  # подписи и прочее из телефона в наш файл не переносим
    return image


def save(con: sqlite3.Connection, company_id: int, data: bytes, *, audit_item_id: int | None = None,
         task_id: int | None = None) -> int:
    if not data:
        raise PhotoError("Фото пустое, снимите ещё раз")
    if len(data) > config.MAX_PHOTO_BYTES:
        raise PhotoError("Фото больше 10 МБ")
    if audit_item_id and con.execute("SELECT COUNT(*) FROM photos WHERE audit_item_id=?",
                                     (audit_item_id,)).fetchone()[0] >= config.PHOTOS_PER_ITEM:
        raise PhotoError(f"Хватит {config.PHOTOS_PER_ITEM} фото на один пункт")
    if con.execute("SELECT COUNT(*) FROM photos WHERE company_id=? AND created_at>=?",
                   (company_id, utcnow()[:10])).fetchone()[0] >= config.PHOTOS_PER_DAY:
        raise PhotoError("Сегодня фото уже слишком много, продолжите завтра")
    if shutil.disk_usage(config.DATA_DIR).free < config.FREE_BYTES:
        raise PhotoError("Место для фото закончилось, мы уже знаем")
    with _hands:
        image = _small(data)
    name = secrets.token_hex(16) + ".jpg"
    image.save(config.DATA_DIR / "photos" / name, "JPEG", quality=88)
    return insert(con, "photos", company_id=company_id, filename=name, audit_item_id=audit_item_id,
                  task_id=task_id, created_at=utcnow())
