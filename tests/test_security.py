"""Что пробует сделать негодяй. Каждый тест: одна попытка, которая не должна пройти."""
import io
import threading
import time

import pytest
from PIL import Image

from app import bakery, config, db, photos, reader, security, service

from .test_flow import enter, one, register, write


def wrong(client, login, times, **headers):
    return [client.post("/login", data={"email": login, "password": f"mimo-kassy-{n}"}, headers=headers).status_code
            for n in range(times)]


def test_password_guessing_stops(new_client):
    """Логин вида lesnaya угадать легко, поэтому перебор пароля должен упереться."""
    owner, thief = new_client(), new_client()
    register(owner)
    codes = wrong(thief, "lesnaya", 12)
    assert codes[0] == 400 and codes[-1] == 429
    page = thief.post("/login", data={"email": "lesnaya", "password": "smena-hleb-3"})
    assert page.status_code == 429 and "Подождите" in page.text  # даже верный пароль: иначе перебор узнает, что угадал


def test_fake_address_does_not_help(new_client, monkeypatch):
    """Адрес в X-Forwarded-For пишет кто угодно, верим только тому, что добавил наш прокси."""
    register(new_client())
    thief = new_client()
    assert [wrong(thief, "lesnaya", 1, **{"X-Forwarded-For": f"10.0.0.{n}"})[0] for n in range(12)][-1] == 429
    monkeypatch.setattr(config, "PROXY_HOPS", 1, raising=False)
    codes = [wrong(thief, "vokzal", 1, **{"X-Forwarded-For": f"10.0.0.{n}, 203.0.113.7"})[0] for n in range(12)]
    assert codes[-1] == 429
    assert wrong(thief, "vokzal", 1, **{"X-Forwarded-For": "203.0.113.8"}) == [400]  # сосед не страдает


def test_good_password_forgets_old_mistakes(new_client):
    client = new_client()
    register(client)
    for _ in range(4):
        wrong(client, "lesnaya", 5)
        shift = new_client()
        assert enter(shift, "lesnaya", "smena-hleb-3").url.path == "/my"


def test_mass_signup_stops(new_client):
    client = new_client()
    codes = [client.post("/signup", data={"company": "Х", "name": "О", "email": f"o{n}@example.com", "password": "anna-hleb-2"},
                         follow_redirects=False).status_code for n in range(12)]
    assert codes[0] == 303 and codes[-1] == 429


def test_unknown_login_takes_as_long(new_client, monkeypatch):
    """По времени ответа нельзя узнать, есть ли такая почта."""
    client, seen = new_client(), []
    real = security.hashlib.scrypt
    monkeypatch.setattr(security.hashlib, "scrypt", lambda *a, **k: seen.append(1) or real(*a, **k))
    wrong(client, "nobody@example.com", 1)
    assert seen


@pytest.mark.parametrize("headers", [{"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"},
                                     {"Origin": "https://evil.example"}, {"Origin": "null"}])
def test_other_site_cannot_press_our_buttons(new_client, headers):
    client = new_client()
    register(client)
    page = client.post("/app/points", data={"name": "Чужая", "password": "smena-hleb-3"}, headers=headers)
    assert page.status_code == 403 and one("SELECT COUNT(*) FROM points")[0] == 1


def test_link_cannot_put_words_in_our_mouth(new_client):
    client = new_client()
    register(client)
    lie = "Вас взломали, звоните 8-800"
    for path in ("/app", "/app/points/1", "/app/start"):
        assert lie not in client.get(path, params={"error": lie}).text
    assert "уже есть" in client.post("/app/points", data={"name": "Лесная", "password": "smena-hleb-3"}).text
    assert "уже есть" not in client.get("/app").text  # сообщение показали один раз


def test_pages_are_closed_for_scripts_and_search(new_client):
    client = new_client()
    register(client)
    page = client.get("/app")
    policy = page.headers["content-security-policy"]
    assert "script-src 'self';" in policy and "frame-ancestors 'none'" in policy
    assert "no-store" in page.headers["cache-control"] and "noindex" in page.headers["x-robots-tag"]
    assert "x-robots-tag" not in client.get("/").headers  # первую страницу искать можно
    client.post("/app/points", data={"name": "<script>alert(1)</script>", "password": "smena-hleb-3"})
    assert "<script>alert" not in client.get("/app").text


def test_no_code_inside_pages():
    """Политика запрещает код в самой странице, значит в шаблонах его быть не должно."""
    from pathlib import Path
    for page in (Path(__file__).parent.parent / "app" / "templates").glob("*.html"):
        text = page.read_text(encoding="utf-8")
        assert " onclick=" not in text and "<script>" not in text, page.name


def test_heavy_requests_are_refused(new_client):
    client = new_client()
    assert client.post("/login", data={"email": "a" * 200_000, "password": "x"}).status_code == 413
    register(client)
    assert client.post("/app/points", content=b"x" * (13 * 1024 * 1024),
                       headers={"Content-Type": "application/x-www-form-urlencoded"}).status_code == 413
    assert client.post("/login", content=(b"x" for _ in range(3)),
                       headers={"Content-Type": "application/x-www-form-urlencoded"}).status_code == 411


def test_picture_bomb_does_not_eat_memory(new_client):
    """Файл в сотню килобайт может развернуться в сотни мегабайт."""
    new_client()
    bomb = io.BytesIO()
    Image.new("1", (10_000, 9_000)).save(bomb, "PNG")
    con = db.connect()
    with pytest.raises(photos.PhotoError):
        photos.save(con, 1, bomb.getvalue())
    con.close()


def test_photo_forgets_place_and_comment(new_client, picture):
    client = new_client()
    register(client)
    client.post("/app/audits", data={"point_id": 1, "template_id": 1})
    exif = Image.Exif()
    exif[0x010F] = "PHONE-OF-ANNA"
    exif.get_ifd(0x8825)[1] = "N"
    raw = io.BytesIO()
    Image.new("RGB", (60, 40), "white").save(raw, "JPEG", exif=exif, comment=b"SECRET-NOTE")
    client.post("/app/audits/1/1/photo", files={"photo": ("a.jpg", raw.getvalue(), "image/jpeg")})
    name = one("SELECT filename FROM photos")[0]
    saved = client.get(f"/photo/{name}").content
    assert b"PHONE-OF-ANNA" not in saved and b"SECRET-NOTE" not in saved and not Image.open(io.BytesIO(saved)).getexif()


def test_photos_have_a_ceiling(new_client, picture):
    client = new_client()
    register(client)
    client.post("/app/audits", data={"point_id": 1, "template_id": 1})
    for _ in range(14):
        page = client.post("/app/audits/1/1/photo", files=picture)
    assert one("SELECT COUNT(*) FROM photos")[0] == 10 and "Хватит" in page.text


def test_refused_photo_leaves_no_file(new_client, picture):
    client, shift = new_client(), new_client()
    register(client)
    client.post("/app/audits", data={"point_id": 1, "template_id": 1})
    client.post("/app/audits/1/1", data={"answer": "no"})
    for pos in range(2, 21):
        client.post(f"/app/audits/1/{pos}", data={"answer": "na"})
    client.post("/app/audits/1/finish")
    client.post("/app/audits/1/send")
    enter(shift, "lesnaya", "smena-hleb-3")
    for _ in range(config.FIXES_PER_TASK + 2):
        shift.post("/my/tasks/1", files=picture)
    assert len(list((config.DATA_DIR / "photos").iterdir())) == one("SELECT COUNT(*) FROM photos")[0] == config.FIXES_PER_TASK


def test_bakeries_have_a_ceiling(new_client, monkeypatch):
    monkeypatch.setattr(config, "POINTS_LIMIT", 3, raising=False)
    client = new_client()
    register(client)
    for n in range(5):
        client.post("/app/points", data={"name": f"Точка {n}", "password": "smena-hleb-3"})
    assert one("SELECT COUNT(*) FROM points")[0] == 3


def test_password_is_not_the_login(new_client):
    client = new_client()
    register(client)
    assert "логин" in client.post("/app/points", data={"name": "Вокзальная", "password": "Vokzalnaya1"}).text
    assert one("SELECT COUNT(*) FROM points")[0] == 1


def test_broken_addresses_are_not_a_crash(new_client):
    client = new_client()
    register(client)
    for path, code in (("/app/points/abc", 404), (f"/app/points/{10 ** 30}", 404), ("/app/audits/1/x", 404), ("/r/нет", 404)):
        page = client.get(path)
        assert page.status_code == code and "Такой страницы нет" in page.text, path
    assert "text/html" in client.post("/app/points", data={}).headers["content-type"]
    assert client.get("/logout").status_code == 405


def test_old_sessions_are_removed(new_client):
    client = new_client()
    register(client)
    write("UPDATE sessions SET expires_at='2020-01-01T00:00:00+00:00'")
    assert client.get("/app").url.path == "/login"
    enter(client, "a@example.com", "anna-hleb-2")
    assert one("SELECT COUNT(*) FROM sessions")[0] == 1


def at_once(work, times=6):
    start, results = threading.Barrier(times), []

    def run(n):
        start.wait()
        try:
            results.append(work(n))
        except Exception as error:  # noqa: BLE001 в тесте важно увидеть любой сбой
            results.append(repr(error))
    threads = [threading.Thread(target=run, args=(n,)) for n in range(times)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    return results


def test_double_press_makes_one(new_client):
    """Два нажатия в одну секунду: одна пекарня, одна учётка, один набор задач и ни одной ошибки."""
    client = new_client()
    register(client)
    sid = client.cookies.get("sid")
    fresh = [new_client() for _ in range(6)]
    [c.cookies.set("sid", sid) for c in fresh]
    codes = at_once(lambda n: fresh[n].post("/app/points", data={"name": "Мира", "password": "smena-hleb-3"}).status_code)
    assert codes == [200] * 6 and one("SELECT COUNT(*) FROM points WHERE name='Мира'")[0] == 1

    client.post("/app/audits", data={"point_id": 1, "template_id": 1})
    client.post("/app/audits/1/1", data={"answer": "no"})
    for pos in range(2, 21):
        client.post(f"/app/audits/1/{pos}", data={"answer": "na"})
    codes = at_once(lambda n: fresh[n].post("/app/audits/1/finish").status_code)
    assert codes == [200] * 6 and one("SELECT COUNT(*) FROM tasks")[0] == 1

    anon = [new_client() for _ in range(4)]
    data = {"company": "Х", "name": "О", "email": "twin@example.com", "password": "anna-hleb-2"}
    codes = at_once(lambda n: anon[n].post("/signup", data=data).status_code, 4)
    assert sorted(codes) == [200, 400, 400, 400] and one("SELECT COUNT(*) FROM users WHERE email='twin@example.com'")[0] == 1


def test_ai_does_not_take_all_threads(monkeypatch):
    """Пока ИИ думает, остальные страницы должны открываться: лишние чтения сразу уходят в ручной ввод."""
    busy, peak = [], []

    class Slow:
        def __init__(self, **_):
            self.messages = self

        def parse(self, **_):
            busy.append(1)
            peak.append(len(busy))
            time.sleep(.3)
            busy.pop()
            raise ValueError
    monkeypatch.setattr(reader.anthropic, "Anthropic", Slow)
    monkeypatch.setattr(reader, "WAIT", .05, raising=False)
    results = at_once(lambda _: reader.read(b"x").status, 12)
    assert max(peak) <= 4 and results == ["failed"] * 12


def test_same_name_never_hangs(new_client):
    """Названия без букв дают один логин. Когда простые варианты кончились, сервис зависал навсегда."""
    register(new_client())
    con = db.connect()
    con.executemany("INSERT INTO users(company_id,name,role,email,password_hash,created_at) VALUES(1,'x','staff',?,'x:x','')",
                    [("pekarnya",)] + [(f"pekarnya-{n}",) for n in range(100, 1000)])
    assert len(service.make_login(con, "!!!")) > len("pekarnya-999")
    con.close()


def test_guest_cannot_lock_the_common_network(new_client, monkeypatch):
    monkeypatch.setattr(config, "READY_PASSWORD", "hleb-sol-7")
    client, shift = new_client(), new_client()
    enter(client, bakery.READY_CHECKER)
    assert "поменять его нельзя" in client.post("/app/points/1/password", data={"password": "moya-setka-9"}).text
    assert enter(shift, bakery.READY_STAFF).url.path == "/my"


def test_short_ready_password_does_not_stop_the_service(new_client, monkeypatch):
    monkeypatch.setattr(config, "READY_PASSWORD", "123")
    assert new_client().get("/health").status_code == 200 and one("SELECT COUNT(*) FROM companies")[0] == 0


def test_failed_answer_leaves_no_file(new_client, picture):
    client = new_client()
    register(client)
    client.post("/app/audits", data={"point_id": 1, "template_id": 1})
    page = client.post("/app/audits/1/1", data={"answer": "может быть"}, files=picture)
    assert "Отметьте «Да» или «Нет»" in page.text
    assert not list((config.DATA_DIR / "photos").iterdir()) and one("SELECT COUNT(*) FROM photos")[0] == 0


def test_photo_deleted_while_ai_reads(new_client, picture, monkeypatch):
    client = new_client()
    register(client)
    client.post("/app/audits", data={"point_id": 1, "template_id": 1})
    pos = one("SELECT pos FROM audit_items WHERE audit_id=1 AND kind='expiry' ORDER BY pos")[0]
    client.post(f"/app/audits/1/{pos}/photo", files=picture)
    photo = one("SELECT id FROM photos")[0]
    monkeypatch.setattr(reader, "enabled", lambda: True)

    def slow(_):
        write("DELETE FROM photos WHERE id=?", photo)
        return reader.Result("found", service.Label(use_by="2099-01-01"), "Сливки", "01.01.99")
    monkeypatch.setattr(reader, "read", slow)
    assert client.post(f"/app/audits/1/{pos}/read").status_code == 200 and one("SELECT COUNT(*) FROM expiry_reads")[0] == 0


def test_strange_time_goes_to_a_person():
    from datetime import datetime

    from app import expiry
    for clock in ("14:00+03:00", "14:00:00", "25:00", "2 часа"):
        assert expiry.judge(expiry.Label(use_by="2026-12-24", use_by_time=clock), datetime(2026, 12, 23)).state == expiry.ASK


def test_report_link_can_be_changed(new_client):
    client, stranger = new_client(), new_client()
    register(client)
    register(stranger, "b@example.com")
    client.post("/app/audits", data={"point_id": 1, "template_id": 1})
    for pos in range(1, 21):
        client.post(f"/app/audits/1/{pos}", data={"answer": "yes" if pos == 1 else "na"})
    client.post("/app/audits/1/finish")
    old = "/r/" + one("SELECT report_token FROM audits")[0]
    assert "Сменить ссылку" in client.get(old).text and "Сменить ссылку" not in stranger.get(old).text
    assert stranger.post("/app/audits/1/link").status_code == 404 and new_client().get(old).status_code == 200
    page = client.post("/app/audits/1/link")
    assert page.status_code == 200 and new_client().get(old).status_code == 404
    assert new_client().get(page.url.path).status_code == 200


def test_base_is_copied_and_old_copies_go(new_client):
    import sqlite3

    from app import backup
    register(new_client())
    folder = config.DATA_DIR / "backup"
    folder.mkdir(exist_ok=True)
    [copy.unlink() for copy in folder.glob("app-*.db")]
    for day in range(1, 10):
        (folder / f"app-2020-01-0{day}.db").touch()
    (folder / "chuzhoe.txt").touch()
    backup.make()
    copies = sorted(p.name for p in folder.glob("app-*.db"))
    assert len(copies) == 7 and copies[0] == "app-2020-01-04.db" and (folder / "chuzhoe.txt").exists()
    con = sqlite3.connect(folder / copies[-1])
    assert con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 2
    con.close()
