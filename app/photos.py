"""Приём фото: проверяем по содержимому, поворачиваем как снято, стираем геометку, уменьшаем."""
import io
import secrets
import shutil
import sqlite3
import threading

from PIL import Image, UnidentifiedImageError
from pillow_heif import register_heif_opener

from . import config
from .db import insert, lock, utcnow, young

register_heif_opener()  # айфон снимает в HEIC
Image.MAX_IMAGE_PIXELS = 60_000_000
LONG_SIDE = 2000
MAX_PIXELS = 50_000_000  # столько снимает хорошая камера
MAX_PICTURE = 20_000_000  # PNG и WEBP камера не снимает, а памяти на них уходит больше всего
FORMATS = ("JPEG", "PNG", "WEBP", "HEIF")
TOO_BIG = "Слишком большая картинка, снимите обычной камерой"
_way = Image.Transpose
TURNS = {2: _way.FLIP_LEFT_RIGHT, 3: _way.ROTATE_180, 4: _way.FLIP_TOP_BOTTOM, 5: _way.TRANSPOSE, 6: _way.ROTATE_270,
         7: _way.TRANSVERSE, 8: _way.ROTATE_90}  # как телефон держали при съёмке
_hands = threading.BoundedSemaphore(1)  # фото разбираем по одному: одно большое занимает до половины памяти
_line = threading.BoundedSemaphore(12)  # столько могут ждать, остальным сразу отказ, иначе встанут и другие страницы


class PhotoError(ValueError):
    """Фото не подошло, текст показываем человеку."""


def drop(con: sqlite3.Connection, photo_id: int) -> None:
    """Остальное записать не вышло: файл без строки в базе потом никто не найдёт."""
    row = con.execute("SELECT filename FROM photos WHERE id=?", (photo_id,)).fetchone()
    (config.DATA_DIR / "photos" / row["filename"]).unlink(missing_ok=True)


def _turn(image: Image.Image) -> Image.Image:
    """Поворачиваем сами: готовый способ заодно переписывает все пометки телефона и на странных падает."""
    try:
        turn = TURNS.get(image.getexif().get(0x0112))
    except Exception:  # noqa: BLE001 пометки испорчены, а сама картинка целая
        turn = None
    return image.transpose(turn) if turn is not None else image


def _small(data: bytes) -> Image.Image:
    try:
        image = Image.open(io.BytesIO(data), formats=FORMATS)
        if image.format in ("JPEG", "MPO") and not image.info.get("progressive"):
            image.draft("RGB", (LONG_SIDE, LONG_SIDE))  # такой разворачивается сразу уменьшенным
        if image.width * image.height > (MAX_PICTURE if image.format in ("PNG", "WEBP") else MAX_PIXELS):
            raise PhotoError(TOO_BIG)
        if image.mode in ("P", "1"):
            image = image.convert("RGBA" if "transparency" in image.info else "RGB")
        image.thumbnail((LONG_SIDE, LONG_SIDE))  # сначала уменьшить: повернуть и перекрасить большое втрое дороже
        image = _turn(image).convert("RGB")
    except PhotoError:
        raise
    except Image.DecompressionBombError as error:
        raise PhotoError(TOO_BIG) from error
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as error:
        raise PhotoError("Это не похоже на фото") from error
    image.info.clear()  # подписи и прочее из телефона в наш файл не переносим
    return image


def save(con: sqlite3.Connection, company_id: int, data: bytes, *, audit_item_id: int | None = None,
         task_id: int | None = None) -> int:
    if not data:
        raise PhotoError("Фото пустое, снимите ещё раз")
    if len(data) > config.MAX_PHOTO_BYTES:
        raise PhotoError("Фото больше 10 МБ")
    _room(con, company_id, audit_item_id)
    if not _line.acquire(blocking=False):
        raise PhotoError("Сейчас много фото, отправьте ещё раз через минуту")
    try:
        with _hands:
            image = _small(data)
    finally:
        _line.release()
    lock(con)
    _room(con, company_id, audit_item_id)  # пока сжимали, второй телефон мог занять последнее место
    name = secrets.token_hex(16) + ".jpg"
    image.save(config.DATA_DIR / "photos" / name, "JPEG", quality=88)
    try:
        return insert(con, "photos", company_id=company_id, filename=name, audit_item_id=audit_item_id,
                      task_id=task_id, created_at=utcnow())
    except sqlite3.IntegrityError as error:  # пока сжимали, проверку удалили
        (config.DATA_DIR / "photos" / name).unlink(missing_ok=True)
        raise PhotoError("Эту проверку уже удалили") from error


def rename(con: sqlite3.Connection, audit_id: int) -> list[str]:
    """Новые адреса у всех фото проверки. Вернёт старые имена: их стирают после записи в базу."""
    lock(con)
    old = []
    for row in con.execute("SELECT id, filename FROM photos WHERE audit_item_id IN (SELECT id FROM audit_items WHERE audit_id=?) "
                           "OR task_id IN (SELECT id FROM task_list WHERE audit_id=?)", (audit_id, audit_id)).fetchall():
        name, folder = secrets.token_hex(16) + ".jpg", config.DATA_DIR / "photos"
        try:
            (folder / name).hardlink_to(folder / row["filename"])
        except FileNotFoundError:
            continue
        con.execute("UPDATE photos SET filename=? WHERE id=?", (name, row["id"]))
        old.append(row["filename"])
    return old


def _room(con: sqlite3.Connection, company_id: int, audit_item_id: int | None) -> None:
    if audit_item_id and con.execute("SELECT COUNT(*) FROM photos WHERE audit_item_id=?",
                                     (audit_item_id,)).fetchone()[0] >= config.PHOTOS_PER_ITEM:
        raise PhotoError(f"Хватит {config.PHOTOS_PER_ITEM} фото на один пункт")
    total, own = con.execute("SELECT COUNT(*), COUNT(CASE WHEN company_id=? THEN 1 END) FROM photos WHERE created_at>=?",
                             (company_id, utcnow()[:10])).fetchone()
    if total >= config.PHOTOS_TOTAL or own >= min(config.PHOTOS_PER_DAY, config.PHOTOS_NEW if young(con, company_id) else config.PHOTOS_PER_DAY):
        raise PhotoError("Сегодня фото уже слишком много, продолжите завтра")
    if shutil.disk_usage(config.DATA_DIR).free < config.FREE_BYTES:
        raise PhotoError("Место для фото закончилось, мы уже знаем")
