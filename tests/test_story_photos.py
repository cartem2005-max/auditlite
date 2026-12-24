"""Фото: сколько, какие, кто видит, что остаётся после возврата."""
import pytest

from app import config
from helpers import audit, image, quick_disk, quick_passwords, start, upload, fill  # noqa: F401
from stories import no_background, invariants, login, network, tasks  # noqa: F401
from test_flow import one, rows


def files():
    return sorted(p.name for p in (config.DATA_DIR / "photos").iterdir())


def names(where="1"):
    return sorted(r["filename"] for r in rows(f"SELECT filename FROM photos WHERE {where} AND filename NOT LIKE 'net-%'"))


@pytest.fixture
def pair(new_client, picture):
    owner = network(new_client, "Лесная")
    audit(owner, no=(6,), send=True)
    return owner, login(new_client, "lesnaya")


def test_every_round_keeps_all_photos(pair, picture):
    owner, shift = pair
    for n in range(1, 4):
        for _ in range(3):  # прислали с трёх телефонов
            shift.post("/my/tasks/1", files=picture)
        assert len(names("task_id=1")) == 3 * n
        assert owner.get("/app/tasks/1").text.count("Ещё фото</span>") == 2  # видно только этот раз
        owner.post("/app/tasks/1/reopen", data={"comment": "ещё"})
    assert files() == names() and len(files()) == 9
    invariants()


def test_checker_sees_the_newest_and_old_stay_in_base(pair, picture):
    owner, shift = pair
    shift.post("/my/tasks/1", files=picture)
    first = names("task_id=1")[0]
    owner.post("/app/tasks/1/reopen", data={"comment": "мутно"})
    shift.post("/my/tasks/1", files=upload(image(size=(80, 80))))
    second = next(n for n in names("task_id=1") if n != first)
    page = owner.get("/app/tasks/1").text
    assert second in page and first not in page
    assert owner.get("/photo/" + first).status_code == 200


def test_report_shows_only_the_accepted_photo(pair, picture):
    owner, shift = pair
    link = "/r/" + one("SELECT report_token FROM audits")[0]
    shift.post("/my/tasks/1", files=picture)
    name = names("task_id=1")[0]
    assert name not in owner.get(link).text
    owner.post("/app/tasks/1/accept")
    assert name in owner.get(link).text
    owner.post("/app/tasks/1/reopen", data={"comment": "обратно"})
    assert name not in owner.get(link).text
    invariants()


def test_accept_waits_until_the_new_photo_is_seen(pair, picture):
    owner, shift = pair
    shift.post("/my/tasks/1", files=picture)
    seen = one("SELECT id FROM photos WHERE task_id=1")[0]
    shift.post("/my/tasks/1", files=picture)
    page = owner.post("/app/tasks/1/accept", data={"photo": seen})
    assert "ещё одно фото" in page.text and tasks()[0]["status"] == "review"
    owner.post("/app/tasks/1/accept", data={"photo": one("SELECT id FROM photos WHERE task_id=1 ORDER BY id DESC")[0]})
    assert tasks()[0]["status"] == "closed"


@pytest.mark.parametrize("fmt, name", [("JPEG", "a.jpg"), ("WEBP", "a.webp"), ("HEIF", "IMG_1.HEIC")])
def test_any_phone_format_closes_a_task(pair, fmt, name):
    owner, shift = pair
    shift.post("/my/tasks/1", files=upload(image(fmt), name))
    stored = names("task_id=1")
    assert tasks()[0]["status"] == "review" and stored[0].endswith(".jpg")
    served = shift.get("/photo/" + stored[0])
    assert served.headers["content-type"] == "image/jpeg" and served.content[:2] == b"\xff\xd8"
    invariants()


@pytest.mark.parametrize("data", [b"", b"%PDF-1.4 ...", image("GIF"), b"\xff\xd8\xff\xe0 broken", b"<svg/>"],
                         ids=["пусто", "pdf", "gif", "битый", "svg"])
def test_wrong_file_leaves_the_task_open(pair, data):
    owner, shift = pair
    page = shift.post("/my/tasks/1", files=upload(data))
    assert 'role="alert"' in page.text and tasks()[0]["status"] == "open" and not names("task_id=1") and not files()
    invariants()


def test_pressing_send_without_choosing_a_file(pair):
    _, shift = pair
    page = shift.post("/my/tasks/1")
    assert "пустое" in page.text and tasks()[0]["status"] == "open"


def test_ten_photos_per_item_then_delete_one_and_add(new_client, picture):
    owner = network(new_client, "Лесная")
    audit_id = start(owner)
    here = f"/app/audits/{audit_id}/2/photo"
    for _ in range(10):
        owner.post(here, files=picture)
    assert "Хватит 10 фото" in owner.post(here, files=picture).text and len(files()) == 10
    victim = one("SELECT id FROM photos ORDER BY id LIMIT 1")[0]
    owner.post(f"{here}/{victim}/delete")
    owner.post(f"{here}/{victim}/delete")  # второе нажатие
    owner.post(here, files=picture)
    assert len(files()) == 10 and files() == names()
    invariants()


def test_photo_of_another_item_cannot_be_deleted_by_wrong_address(new_client, picture):
    owner = network(new_client, "Лесная")
    audit_id = start(owner)
    owner.post(f"/app/audits/{audit_id}/2/photo", files=picture)
    owner.post(f"/app/audits/{audit_id}/8/photo/1/delete")
    assert len(files()) == 1


def test_after_finish_photos_are_frozen(new_client, picture):
    owner = network(new_client, "Лесная")
    audit_id = start(owner)
    owner.post(f"/app/audits/{audit_id}/2/photo", files=picture)
    fill(audit_id)
    owner.post(f"/app/audits/{audit_id}/finish")
    before = files()
    owner.post(f"/app/audits/{audit_id}/2/photo", files=picture)
    owner.post(f"/app/audits/{audit_id}/2/photo/1/delete")
    owner.post(f"/app/audits/{audit_id}/2", data={"answer": "no"}, files=picture)
    assert files() == before


def test_deleted_check_takes_its_photos(new_client, picture):
    owner = network(new_client, "Лесная")
    audit_id = start(owner)
    for pos in (2, 4, 9):
        owner.post(f"/app/audits/{audit_id}/{pos}/photo", files=picture)
    owner.post(f"/app/audits/{audit_id}/delete")
    assert not files() and not rows("SELECT * FROM photos") and not rows("SELECT * FROM audit_items")


def test_new_report_link_keeps_both_kinds_of_photos_working(new_client, picture):
    owner = network(new_client, "Лесная")
    audit_id = start(owner)
    owner.post(f"/app/audits/{audit_id}/6/photo", files=picture)
    fill(audit_id, no=(6,))
    owner.post(f"/app/audits/{audit_id}/finish")
    owner.post(f"/app/audits/{audit_id}/send")
    shift = login(new_client, "lesnaya")
    shift.post("/my/tasks/1", files=picture)
    old = names()
    owner.post(f"/app/audits/{audit_id}/link")
    assert not set(old) & set(names()) and len(names()) == 2 and files() == names()
    assert all(owner.get("/photo/" + n).status_code == 404 for n in old)
    page = owner.get("/app/tasks/1").text
    assert all(n in page for n in names())
    owner.post("/app/tasks/1/accept")
    assert tasks()[0]["status"] == "closed"
    invariants()
