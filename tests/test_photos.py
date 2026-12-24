"""Фото: форматы, повороты, пустой и тяжёлый файл, потолки, удаление."""
import pytest
from PIL import Image

from app import config
from test_flow import one, rows
from helpers import image, owner_of, quick_disk, quick_passwords, start, upload  # noqa: F401


@pytest.fixture
def at_photo(new_client):
    owner = owner_of(new_client)
    start(owner)

    def send(data, name="a.jpg"):
        return owner.post("/app/audits/1/2/photo", files=upload(data, name))

    return owner, send


def saved_image():
    name = one("SELECT filename FROM photos")[0]
    return Image.open(config.DATA_DIR / "photos" / name)


@pytest.mark.parametrize("fmt, mode", [("JPEG", "RGB"), ("JPEG", "L"), ("JPEG", "CMYK"), ("PNG", "RGBA"),
                                       ("PNG", "P"), ("WEBP", "RGB"), ("HEIF", "RGB")])
def test_phone_formats_become_jpeg(at_photo, fmt, mode):
    _, send = at_photo
    send(image(fmt, mode=mode))
    assert saved_image().format == "JPEG" and saved_image().mode == "RGB"


@pytest.mark.parametrize("data", [image("GIF"), image("BMP"), image("TIFF"), b"%PDF-1.7 hello",
                                  b"<html><script>1</script></html>", image()[:100], b"\xff\xd8\xff"],
                         ids=["gif", "bmp", "tiff", "pdf", "html", "half-jpeg", "header-only"])
def test_not_a_photo_is_refused_with_words(at_photo, data):
    _, send = at_photo
    page = send(data)
    assert page.status_code == 200 and "не похоже на фото" in page.text
    assert one("SELECT COUNT(*) FROM photos")[0] == 0 and not list((config.DATA_DIR / "photos").iterdir())


@pytest.mark.parametrize("turn, size", [(1, (60, 40)), (3, (60, 40)), (6, (40, 60)), (8, (40, 60))])
def test_photo_is_turned_as_it_was_shot(at_photo, turn, size):
    _, send = at_photo
    exif = Image.Exif()
    exif[0x0112] = turn
    send(image(exif=exif))
    assert saved_image().size == size


@pytest.mark.parametrize("big, small", [((4000, 3000), (2000, 1500)), ((3000, 6000), (1000, 2000)), ((800, 600), (800, 600))])
def test_big_photo_shrinks_small_one_stays(at_photo, big, small):
    _, send = at_photo
    send(image(size=big))
    assert saved_image().size == small


@pytest.mark.parametrize("extra, saved, words", [(0, 1, ""), (1, 0, "больше 10 МБ")])
def test_ten_megabytes_is_the_border(at_photo, extra, saved, words):
    _, send = at_photo
    data = image()
    page = send(data + b"\0" * (config.MAX_PHOTO_BYTES - len(data) + extra))
    assert one("SELECT COUNT(*) FROM photos")[0] == saved and words in page.text


def test_empty_file_asks_to_shoot_again(at_photo):
    _, send = at_photo
    assert "Фото пустое" in send(b"").text


@pytest.mark.parametrize("setting, value, words", [("FREE_BYTES", 10 ** 18, "Место для фото закончилось"),
                                                   ("PHOTOS_PER_DAY", 0, "слишком много")])
def test_disk_and_daily_ceilings_speak_human(at_photo, monkeypatch, setting, value, words):
    _, send = at_photo
    monkeypatch.setattr(config, setting, value)
    assert words in send(image()).text and one("SELECT COUNT(*) FROM photos")[0] == 0


def test_deleted_photo_is_gone_from_disk_and_web(at_photo, new_client):
    owner, send = at_photo
    send(image())
    name = one("SELECT filename FROM photos")[0]
    assert new_client().get(f"/photo/{name}").status_code == 200
    owner.post("/app/audits/1/2/photo/1/delete")
    assert new_client().get(f"/photo/{name}").status_code == 404
    assert not list((config.DATA_DIR / "photos").iterdir())


@pytest.mark.parametrize("name", ["..%2Fapp.db", "%2E%2E%2Fapp.db", "app.db", "1", "%27%20OR%201=1--"])
def test_photo_address_gives_only_photos(at_photo, name):
    owner, send = at_photo
    send(image())
    assert owner.get(f"/photo/{name}").status_code == 404


def test_parallel_photo_names_do_not_collide(at_photo):
    _, send = at_photo
    send(image()), send(image())
    assert len({r["filename"] for r in rows("SELECT filename FROM photos")}) == 2
