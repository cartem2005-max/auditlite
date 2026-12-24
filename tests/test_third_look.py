"""Находки второй проверки 24.12: общий запас фото, память, вход, место на диске."""
import io
import threading
import time
from http.client import HTTPConnection
from urllib.parse import urlencode

import pytest
import uvicorn

from app import bakery, config, db, drafter, guard, main, market, photos
from test_flow import one, write
from helpers import image, owner_of, quick_disk, quick_passwords, start, upload  # noqa: F401

SCRIPT = {"X-Script": "1"}
ENTER = {"email": "a@example.com", "password": "anna-hleb-2"}


# --- фото ---

def test_new_networks_share_one_stock_of_photos(new_client, monkeypatch):
    """Шестнадцать пустых сетей забирали общий запас, и до завтра фото не принимали ни у кого."""
    monkeypatch.setattr(config, "PHOTOS_NEW_TOTAL", 2)
    for n in range(3):
        owner_of(new_client, f"n{n}@example.com")
    con = db.connect()
    photos.save(con, 1, image())
    photos.save(con, 2, image())
    con.commit()
    with pytest.raises(photos.PhotoError, match="слишком много"):
        photos.save(con, 3, image())
    con.execute("UPDATE companies SET created_at='2026-01-01T00:00:00+00:00' WHERE id=3")
    assert photos.save(con, 3, image())  # тех, кто давно с нами, это не касается
    con.close()


def test_photo_in_line_is_not_read_into_memory(new_client, monkeypatch):
    owner_of(new_client)

    class OnDisk(io.BytesIO):
        def read(self, *_):
            pytest.fail("прочитали до очереди")

    monkeypatch.setattr(photos, "_line", type("Full", (), {"acquire": lambda *_, **__: False})())
    con = db.connect()
    with pytest.raises(photos.PhotoError, match="много фото"):
        photos.save(con, 1, OnDisk(image()))
    con.close()


def test_big_form_without_a_photo_is_refused(new_client):
    owner = owner_of(new_client)
    audit_id = start(owner)
    assert owner.post(f"/app/audits/{audit_id}/1", data={"answer": "yes", "x": "a" * guard.FORM_BYTES}).status_code == 413
    assert owner.post(f"/app/audits/{audit_id}/1", data={"answer": "yes"}).status_code == 200


def test_photo_waits_for_a_free_place(new_client, monkeypatch):
    owner = owner_of(new_client)
    audit_id = start(owner)
    monkeypatch.setattr(guard.UPLOADS, "total", 0)
    threading.Timer(.5, setattr, (guard.UPLOADS, "total", 16)).start()
    big = image() + b"\0" * guard.FORM_BYTES
    assert owner.post(f"/app/audits/{audit_id}/1", data={"answer": "yes"}, files=upload(big)).status_code == 200
    assert one("SELECT COUNT(*) FROM photos")[0] == 1 and guard.UPLOADS.now == {}


@pytest.fixture
def live(new_client):
    """Настоящий сервер: у тестового клиента соединения нет, рваться нечему."""
    server = uvicorn.Server(uvicorn.Config(main.app, port=0, log_level="warning", lifespan="off"))
    thread = threading.Thread(target=server.run, daemon=True)
    new_client()
    thread.start()
    while not server.started:
        time.sleep(.02)
    yield server.servers[0].sockets[0].getsockname()[1]
    server.should_exit = True
    thread.join(5)


@pytest.mark.parametrize("size, code, words", [(8_000_000, 503, "слишком много фото"), (15_000_000, 413, "Слишком большой файл")])
def test_refusal_reaches_the_sender_of_a_big_file(live, monkeypatch, size, code, words):
    """Сервер отвечал, не дочитав файл. Кто закрывает соединение после запроса, получал обрыв вместо ответа."""
    monkeypatch.setattr(guard, "PATIENCE", 0)
    monkeypatch.setattr(guard.UPLOADS, "total", 0)
    line = HTTPConnection("127.0.0.1", live, timeout=20)
    line.request("POST", "/app/audits/1/1", b"0" * size, {"Content-Type": "multipart/form-data; boundary=x", "Connection": "close"})
    answer = line.getresponse()
    assert answer.status == code and words in answer.read().decode()
    line.close()


def half(port: int, chunks: list, pause: float) -> tuple[int, str]:
    """Обещаем большой файл, шлём кусками и смотрим, что ответят."""
    line = HTTPConnection("127.0.0.1", port, timeout=20)
    line.putrequest("POST", "/app/audits/1/1/photo")
    line.putheader("Content-Type", "multipart/form-data; boundary=x")
    line.putheader("Content-Length", "300000")
    line.endheaders()
    for chunk in chunks:
        line.send(chunk)
        time.sleep(pause)
    answer = line.getresponse()
    said = answer.status, answer.read().decode()
    line.close()
    return said


def test_lost_phone_frees_its_place(live, monkeypatch):
    """Шестнадцать пропавших телефонов занимали очередь, и фото не принимали ни у кого."""
    monkeypatch.setattr(guard, "SILENCE", .3)
    code, said = half(live, [b"--x\r\n"], 0)
    assert code == 503 and "Связь пропала" in said and guard.UPLOADS.now == {}


def test_endless_sending_has_an_end(live, monkeypatch):
    monkeypatch.setattr(guard, "SENDING", .5)
    code, said = half(live, [b"0" * 1000] * 10, .1)
    assert code == 503 and "Связь пропала" in said and guard.UPLOADS.now == {}


def test_slow_phone_is_not_a_lost_one(live, monkeypatch):
    monkeypatch.setattr(guard, "SILENCE", 1)
    start, end = b'--x\r\nContent-Disposition: form-data; name="photo"; filename="a.jpg"\r\n\r\n', b"\r\n--x--\r\n"
    body = start + b"0" * (300_000 - len(start + end)) + end
    code, _ = half(live, [body[n:n + 30_000] for n in range(0, 300_000, 30_000)], .15)
    assert code == 303  # дошло целиком, и того, кто не вошёл, отправили на вход


def test_the_longest_text_fits_a_form():
    assert len(urlencode({"about": "🥐" * drafter.MAX_ABOUT})) < guard.FORM_BYTES / 2


def test_audit_finished_while_photo_shrinks(new_client, monkeypatch):
    start(owner_of(new_client))
    real = photos._small

    def slow(data):
        write("UPDATE audits SET finished_at='2026-12-24T10:00:00+00:00'")
        return real(data)

    monkeypatch.setattr(photos, "_small", slow)
    con = db.connect()
    with pytest.raises(photos.PhotoError, match="уже завершена"):
        photos.save(con, 1, image(), audit_item_id=1)
    con.close()
    assert not list((config.DATA_DIR / "photos").iterdir())


def test_lost_folder_of_photos_comes_back(new_client):
    owner_of(new_client)
    (config.DATA_DIR / "photos").rmdir()
    con = db.connect()
    assert photos.save(con, 1, image())
    con.close()


def test_more_than_ten_products_fit_one_item(new_client, monkeypatch):
    monkeypatch.setattr(config, "PHOTOS_PER_ITEM", 1)
    monkeypatch.setattr(config, "DATES_PER_ITEM", 2)
    start(owner_of(new_client))
    dated, plain = (one("SELECT id FROM audit_items WHERE kind=? ORDER BY id", kind)[0] for kind in ("expiry", "plain"))
    con = db.connect()
    for item, most in ((dated, 2), (plain, 1)):
        for _ in range(most):
            photos.save(con, 1, image(), audit_item_id=item)
        with pytest.raises(photos.PhotoError, match=f"Хватит {most} фото"):
            photos.save(con, 1, image(), audit_item_id=item)
    con.close()


def test_health_tells_that_the_disk_is_almost_full(new_client, monkeypatch):
    client = new_client()
    assert "disk" not in client.get("/health").json()
    monkeypatch.setattr(config, "FREE_BYTES", 10 ** 18)
    said = client.get("/health")
    assert said.status_code == 200 and "мало места" in said.json()["disk"]


# --- вход ---

def test_login_of_the_ready_network_cannot_be_locked(new_client):
    """Логин готовой сети видят все. Триста чужих паролей закрывали её на час."""
    for login, shared in ((bakery.READY_CHECKER, True), (bakery.READY_STAFF, True), ("a@example.com", False)):
        for n in range(300):
            guard.LOGIN_EVERYWHERE.hit(login)
        assert guard.login_allowed(login, "203.0.113.9", shared) == shared
    assert [guard.login_allowed(bakery.READY_STAFF, "203.0.113.10", True) for _ in range(9)] == [True] * 8 + [False]


@pytest.mark.parametrize("came, to", [("/app/audits/1/2", "/app/audits/1/2"), ("/my/tasks/1", "/app"), ("//evil.example/app", "/app"), ("", "/app")])
def test_login_returns_to_the_same_page(new_client, came, to):
    owner = owner_of(new_client)
    start(owner)
    write("DELETE FROM sessions")
    lost = owner.post("/app/audits/1/2", data={"answer": "yes"}, headers=SCRIPT | ({"Referer": f"http://testserver{came}"} if came else {}))
    assert lost.headers["x-to"] == "/login"
    assert owner.post("/login", data=ENTER, follow_redirects=False).headers["location"] == to
    owner.post("/logout")
    assert owner.post("/login", data=ENTER, follow_redirects=False).headers["location"] == "/app"  # второй раз уже не помним


def test_foreign_page_is_not_remembered(new_client):
    owner = owner_of(new_client)
    write("DELETE FROM sessions")
    owner.post("/app/audits/1/2", data={"answer": "yes"}, headers={"Referer": "http://evil.example/app/me"})
    assert owner.post("/login", data=ENTER, follow_redirects=False).headers["location"] == "/app"


def test_an_hour_is_called_an_hour(new_client, monkeypatch):
    monkeypatch.setattr(guard.SIGNUP_TRY, "times", 0)
    page = new_client().post("/signup", data={"company": "Хлеб", "name": "Анна", "email": "z@example.com", "password": "hleb-sol-77"})
    assert page.status_code == 429 and "через час" in page.text and "15 минут" not in page.text
    monkeypatch.setattr(guard.LOGIN_PLACE, "times", 0)
    assert "15 минут" in new_client().post("/login", data=ENTER).text


# --- заявка ---

def test_request_keeps_the_tick_and_explains_the_nick(new_client, monkeypatch):
    monkeypatch.setattr(config, "LEADS_OWNER", "Проверка")
    form, client = {"name": "Марина", "contact": "marina_hleb", "size": market.SIZES[0], "agree": "1"}, new_client()
    page = client.post("/request", data=form)
    assert page.status_code == 400 and "Поставьте перед ним @" in page.text
    assert 'name="agree" value="1" required checked' in page.text
    assert client.post("/request", data=form | {"contact": "@marina_hleb"}, follow_redirects=False).headers["location"] == "/request/done"
    assert one("SELECT contact FROM leads")[0] == "@marina_hleb"
