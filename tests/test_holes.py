"""Дыры, найденные проверкой 24.12: уронить сервис, закрыть вход другому, выбрать общий запас, забить диск."""
import threading

import pytest
from PIL import Image

from app import config, db, drafter, guard, main, market, photos, service
from test_flow import one, rows, write
from helpers import image, owner_of, quick_disk, quick_passwords, start, upload  # noqa: F401


# --- фото, которое разворачивается на всю память ---

@pytest.mark.parametrize("data", [
    pytest.param(lambda: image("WEBP", (5000, 4100)), id="webp"),
    pytest.param(lambda: image("PNG", (5000, 4100)), id="png"),
    pytest.param(lambda: image("JPEG", (7200, 7200), progressive=True), id="progressive"),
])
def test_huge_picture_is_refused_before_it_is_unpacked(data, monkeypatch):
    monkeypatch.setattr(Image.Image, "thumbnail", lambda *_: pytest.fail("развернули"))
    with pytest.raises(photos.PhotoError, match="Слишком большая"):
        photos._small(data())


def test_big_phone_photo_still_goes():
    assert photos._small(image("JPEG", (8000, 6000))).size == (2000, 1500)
    assert photos._small(image("HEIF", (4200, 3000))).size == (2000, 1429)


def test_picture_shrinks_before_it_is_turned(monkeypatch):
    seen, real = [], photos.ImageOps.exif_transpose
    monkeypatch.setattr(photos.ImageOps, "exif_transpose", lambda im: seen.append(im.size) or real(im))
    exif = Image.Exif()
    exif[0x0112] = 6
    assert photos._small(image("PNG", (4000, 3000), exif=exif)).size == (1500, 2000) and seen == [(2000, 1500)]


def test_photos_wait_in_a_short_line(new_client, monkeypatch):
    """Остальные страницы не должны ждать, пока разберут чужую пачку фото."""
    owner_of(new_client)
    monkeypatch.setattr(photos, "_line", threading.BoundedSemaphore(1))
    con = db.connect()
    photos._line.acquire()
    with pytest.raises(photos.PhotoError, match="много фото"):
        photos.save(con, 1, image())
    photos._line.release()
    assert photos.save(con, 1, image())
    with pytest.raises(photos.PhotoError):
        photos.save(con, 1, b"ne foto")
    assert photos._line.acquire(blocking=False)  # место освободилось и после ошибки
    con.close()


def test_audit_deleted_while_photo_shrinks(new_client):
    owner_of(new_client)
    con = db.connect()
    with pytest.raises(photos.PhotoError, match="уже удалили"):
        photos.save(con, 1, image(), audit_item_id=777)
    con.close()
    assert not list((config.DATA_DIR / "photos").iterdir())


# --- вход ---

def test_stranger_cannot_lock_the_owner_out(new_client, monkeypatch):
    monkeypatch.setattr(config, "PROXY_HOPS", 1)
    owner_of(new_client)
    home, new_place = {"X-Forwarded-For": "203.0.113.7"}, {"X-Forwarded-For": "203.0.113.8"}
    enter = {"email": "a@example.com", "password": "anna-hleb-2"}
    good = one("SELECT password_hash FROM users WHERE email='a@example.com'")[0]
    monkeypatch.setattr(main.security, "check_password", lambda password, stored: stored == good and password == enter["password"])
    assert new_client().post("/login", data=enter, headers=home).status_code == 200
    for n in range(300):
        guard.login_allowed("a@example.com", f"10.0.{n // 250}.{n}")
    assert new_client().post("/login", data=enter, headers=new_place).status_code == 429
    assert new_client().post("/login", data=enter, headers=home).status_code == 200
    wrong = [new_client().post("/login", data=enter | {"password": "mimo-kassy-1"}, headers=home).status_code for _ in range(9)]
    assert wrong == [400] * 8 + [429]  # со знакомого адреса подбирать тоже нельзя


def test_two_address_headers_are_read_as_one(monkeypatch):
    from starlette.requests import Request
    monkeypatch.setattr(config, "PROXY_HOPS", 1)
    headers = [(b"x-forwarded-for", b"10.0.0.1"), (b"x-forwarded-for", b"203.0.113.7")]
    assert guard.visitor(Request({"type": "http", "headers": headers, "client": ("127.0.0.1", 1)})) == "203.0.113.7"


def test_body_of_unknown_size_is_refused(new_client):
    page = new_client().post("/login", data={"email": "a", "password": "b"}, headers={"Transfer-Encoding": "chunked"})
    assert page.status_code == 411


# --- общий запас чтений ИИ ---

def spend(company_id: int) -> int:
    con, taken = db.connect(), 0
    while service.ai_allowed(con, company_id):
        taken += 1
    con.commit()
    con.close()
    return taken


def test_new_networks_cannot_take_everything(new_client, monkeypatch):
    monkeypatch.setattr(config, "AI_COMPANY_LIMIT", 4)
    monkeypatch.setattr(config, "AI_NEW_LIMIT", 10)
    monkeypatch.setattr(config, "AI_DAILY_LIMIT", 12)
    new_client()
    for n in range(8):
        write("INSERT INTO companies(name,is_demo,created_at) VALUES('x',?,?)", n == 7, "2020-01-01T00:00:00+00:00" if n >= 6 else db.utcnow())
    assert [spend(n) for n in range(1, 7)] == [4, 4, 2, 0, 0, 0]
    assert spend(7) == 2  # старой сети досталось то, что осталось до общего потолка
    assert spend(8) == 4  # у сети для показа запас свой


def test_stories_after_the_limit_leave_no_rows(new_client, monkeypatch):
    owner = owner_of(new_client)
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "net")
    monkeypatch.setattr(config, "AI_COMPANY_LIMIT", 0)
    for n in range(3):
        assert "ИИ закончился" in owner.post("/app/checklist/about", data={"about": f"У нас есть столики, зал {n}"}).text
    assert not rows("SELECT * FROM ai_drafts")


def test_stories_do_not_take_all_threads(monkeypatch):
    """Четыре рассказа думают, пятый сразу получает отказ и уходит отмечать руками."""
    ready, door, results = threading.Semaphore(0), threading.Event(), []

    def slow(*_):
        ready.release()
        door.wait(20)
        return "готово"
    monkeypatch.setattr(drafter, "_ask", slow)
    monkeypatch.setattr(drafter, "WAIT", .02)
    crowd = [threading.Thread(target=lambda: results.append(drafter.ask("рассказ"))) for _ in range(4)]
    [t.start() for t in crowd]
    [ready.acquire(timeout=20) for _ in crowd]
    assert drafter.ask("пятый") is drafter.FAILED
    door.set()
    [t.join() for t in crowd]
    assert results == ["готово"] * 4 and drafter.ask("место освободилось") == "готово"


# --- место на диске и в базе ---

@pytest.mark.parametrize("setting, born, words", [("PHOTOS_NEW", None, True), ("PHOTOS_NEW", "2020-01-01T00:00:00+00:00", False),
                                                  ("PHOTOS_TOTAL", "2020-01-01T00:00:00+00:00", True)])
def test_photo_ceilings(new_client, monkeypatch, setting, born, words):
    owner = owner_of(new_client)
    if born:
        write("UPDATE companies SET created_at=?", born)
    start(owner)
    monkeypatch.setattr(config, setting, 0)
    page = owner.post("/app/audits/1/2/photo", files=upload(image()))
    assert ("слишком много" in page.text) is words


def test_dates_in_one_question_have_a_ceiling(new_client, monkeypatch):
    owner = owner_of(new_client)
    start(owner)
    pos = one("SELECT pos FROM audit_items WHERE kind='expiry' ORDER BY pos")[0]
    monkeypatch.setattr(config, "DATES_PER_ITEM", 2)
    pages = [owner.post(f"/app/audits/1/{pos}/expiry", data={"product": "Сливки", "use_by": "2027-01-20"}).text for _ in range(3)]
    assert "Хватит 2 дат" in pages[-1] and "Хватит" not in pages[1] and one("SELECT COUNT(*) FROM expiry_reads")[0] == 2


# --- отчёт ушёл не тому ---

def test_new_link_closes_old_photo_addresses(new_client):
    owner = owner_of(new_client)
    start(owner)
    owner.post("/app/audits/1/2/photo", files=upload(image()))
    write("UPDATE audit_items SET answer='yes'")
    write("UPDATE audits SET finished_at='2026-12-24T09:00:00+00:00'")
    old = one("SELECT filename FROM photos")[0]
    stranger = new_client()
    assert stranger.get(f"/photo/{old}").status_code == 200
    page = owner.post("/app/audits/1/link")
    new = one("SELECT filename FROM photos")[0]
    assert new != old and new in page.text and stranger.get(f"/photo/{new}").status_code == 200
    assert stranger.get(f"/photo/{old}").status_code == 404
    assert [f.name for f in (config.DATA_DIR / "photos").iterdir()] == [new]


# --- мелочи ---

def test_one_bad_request_does_not_stop_the_others(new_client, monkeypatch):
    new_client()
    monkeypatch.setattr(config, "TG_BOT_TOKEN", "1:x")
    monkeypatch.setattr(config, "TG_CHAT_ID", "7")
    for name in ("плохая", "вторая", "третья"):
        write("INSERT INTO leads(name,contact,size,created_at) VALUES(?,'@kontakt','1',?)", name, db.utcnow())

    def tell(lead):
        if lead["name"] == "плохая":
            raise OSError
    monkeypatch.setattr(market, "tell", tell)
    with pytest.raises(OSError):
        market.deliver()
    assert [r["name"] for r in rows("SELECT name FROM leads WHERE sent_at IS NULL")] == ["плохая"]


def test_error_page_is_protected_too(new_client, monkeypatch):
    from fastapi.testclient import TestClient
    new_client()
    monkeypatch.setattr(service, "typed_login", lambda _: 1 / 0)
    page = TestClient(main.app, raise_server_exceptions=False).post("/login", data={"email": "a", "password": "b"})
    assert page.status_code == 500 and "Traceback" not in page.text
    assert "default-src 'none'" in page.headers["Content-Security-Policy"] and page.headers["X-Content-Type-Options"] == "nosniff"
