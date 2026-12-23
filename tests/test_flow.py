"""Сквозной сценарий через настоящие страницы, как в браузере."""
import re
from datetime import date, timedelta

from app import db


def register(client, email="a@example.com"):
    page = client.post("/signup", data={"company": "Хлеб", "email": email, "password": "12345678"})
    assert page.url.path == "/app"
    client.post("/app/points", data={"name": "Лесная", "responsible": "Марина"})
    client.post("/app/templates/bakery")


def one(sql, *args):
    con = db.connect()
    try:
        return con.execute(sql, args).fetchone()
    finally:
        con.close()


def pass_audit(client, picture, use_by):
    page = client.post("/app/audits", data={"point_id": 1, "template_id": 1})
    base = page.url.path.rsplit("/", 1)[0]
    for item_pos, kind, need_photo in [tuple(r) for r in _items(int(base.rsplit("/", 1)[1]))]:
        here = f"{base}/{item_pos}"
        if need_photo:
            client.post(here + "/photo", files=picture)
        if kind == "expiry":
            client.post(here + "/expiry", data={"product": "Сливки", "use_by": use_by.isoformat()})
            answer = one("SELECT answer FROM audit_items WHERE audit_id=? AND pos=?", int(base.rsplit("/", 1)[1]), item_pos)[0]
        else:
            answer = "yes"
        page = client.post(here, data={"answer": answer})
    assert page.url.path == base + "/finish"
    return base


def _items(audit_id):
    con = db.connect()
    try:
        return con.execute("SELECT pos,kind,need_photo FROM audit_items WHERE audit_id=? ORDER BY pos", (audit_id,)).fetchall()
    finally:
        con.close()


def test_expired_cream_becomes_a_task_and_is_closed_by_photo(new_client, picture):
    client = new_client()
    register(client)
    base = pass_audit(client, picture, date.today() - timedelta(days=5))
    report = client.post(base + "/finish")
    assert "65 из 100" in report.text and "Есть критичное нарушение" in report.text
    client.post(base + "/finish")
    assert one("SELECT COUNT(*) FROM tasks")[0] == 2

    guest = new_client()  # сотрудник без входа, только ссылка
    link = "/t/" + re.search(r'/t/([\w-]+)"', report.text)[1]
    assert "Просрочено на 5 дней".lower() in guest.get(link).text
    assert "Закрыта" not in guest.post(link, files={"photo": ("x.jpg", b"not a photo", "image/jpeg")}).text
    assert "Закрыта" in guest.post(link, files=picture).text

    task = one("SELECT * FROM tasks WHERE token=?", link[3:])
    client.post(f"/app/tasks/{task['id']}/reopen", data={"comment": "не видно полку"})
    assert "не видно полку" in guest.get(link).text
    assert one("SELECT status FROM tasks WHERE id=?", task["id"])[0] == "open"
    assert "Закрыта" in guest.post(link, files=picture).text
    kinds = {r for r in ("signup", "first_template", "first_audit", "first_task", "first_closed_task")
             if one("SELECT 1 FROM events WHERE type=?", r)}
    assert len(kinds) == 5


def test_fresh_products_give_full_score(new_client, picture):
    client = new_client()
    register(client)
    base = pass_audit(client, picture, date.today() + timedelta(days=30))
    assert "100 из 100" in client.post(base + "/finish").text
    assert one("SELECT COUNT(*) FROM tasks")[0] == 0


def test_cannot_finish_halfway_or_hide_expired(new_client):
    client = new_client()
    register(client)
    client.post("/app/audits", data={"point_id": 1, "template_id": 1})
    assert "Не закончено" in client.post("/app/audits/1/finish").text
    client.post("/app/audits/1/4/expiry", data={"product": "Сливки", "use_by": "2026-01-10"})
    assert "найдена просрочка" in client.post("/app/audits/1/4", data={"answer": "yes"}).text
    assert one("SELECT answer FROM audit_items WHERE audit_id=1 AND pos=4")[0] == "no"


def test_strangers_see_nothing(new_client, picture):
    owner, stranger = new_client(), new_client()
    register(owner)
    owner.post("/app/audits", data={"point_id": 1, "template_id": 1})
    register(stranger, "b@example.com")
    for path in ("/app/points/1", "/app/audits/1/1", "/app/audits/1/finish"):
        assert stranger.get(path).status_code == 404
    assert stranger.post("/app/audits/1/2/photo", files=picture).status_code == 404
    token = one("SELECT report_token FROM audits")[0]
    assert stranger.get("/r/" + token).status_code == 404  # проверка не завершена
    assert stranger.get("/r/nope").status_code == stranger.get("/t/nope").status_code == 404
    assert new_client().get("/app").url.path == "/login"


def test_every_demo_guest_gets_a_copy(new_client):
    first, second = new_client(), new_client()
    page = first.post("/demo")
    assert page.text.index("Пекарня на Лесной") < page.text.index("Южный рынок")
    assert "Просрочено задач: 1" in page.text
    second.post("/demo")
    first.post("/app/points", data={"name": "Только у первого"})
    assert "Только у первого" not in second.get("/app").text
    report = one("SELECT report_token FROM audits WHERE score=65")
    assert "Просрочено на 1 день".lower() in first.get("/r/" + report[0]).text


def test_health(new_client):
    assert new_client().get("/health").json() == {"status": "ok"}
