"""Фото дошло, а ответ сервера потерялся. Страница спрашивает ещё раз (landed в send.js) и по этим признакам видит, что фото на месте."""
import re
from pathlib import Path

from app import photos
from helpers import audit, image, owner_of, quick_disk, quick_passwords, shift_of, start, upload  # noqa: F401

SCRIPT = (Path(photos.__file__).parent / "static" / "send.js").read_text("utf-8")
DATE = "/app/audits/1/4"


def shot(client, path):
    found = re.search(r'<img class="real[^"]*" src="([^"]+)"', client.get(path).text)
    return found and found[1]


def test_the_bakery_task_moves_on_after_the_photo(new_client):
    audit(owner_of(new_client), no=(1,), send=True)
    shift = shift_of(new_client)
    assert shift.get("/my/tasks/1", follow_redirects=False).status_code == 200
    shift.post("/my/tasks/1", files=upload(image()))
    assert shift.get("/my/tasks/1").url.path == "/my/audits/1"


def test_the_checker_sees_another_picture_after_the_photo(new_client):
    owner = owner_of(new_client)
    start(owner)
    assert shot(owner, DATE) is None
    owner.post(DATE + "/photo", files=upload(image()))
    first = shot(owner, DATE)
    owner.post(DATE + "/expiry", data={"product": "Торт", "use_by": "2099-01-20", "photo": 1})
    assert first and shot(owner, DATE) == first
    owner.post(DATE + "/photo", files=upload(image()))
    assert shot(owner, DATE) not in (None, first)


def test_signed_out_is_not_taken_for_delivered(new_client):
    assert new_client().get("/my/tasks/1").url.path == "/login"
    assert r"/\/(login|enter)\b/" in SCRIPT


def test_the_phone_and_the_server_keep_the_same_size():
    assert int(re.search(r"LONG_SIDE = (\d+)", SCRIPT)[1]) == photos.LONG_SIDE
