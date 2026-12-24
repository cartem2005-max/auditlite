"""Разные люди: кто только смотрит, кто делит один телефон, кто жмёт не по порядку, кто забыл пароль, новичок."""
import pytest

from app import guard
from helpers import audit, clock, fill, quick_disk, quick_passwords, start, upload, image  # noqa: F401
from stories import no_background, add_point, invariants, login, network, point, statuses, tasks  # noqa: F401
from test_flow import one, rows, write


def dump():
    """Всё, что меняют люди. Сессии не считаем: вход сам по себе ничего не портит."""
    tables = ("companies", "points", "templates", "template_items", "audits", "audit_items", "tasks", "photos", "expiry_reads")
    return {t: [tuple(r) for r in rows(f"SELECT * FROM {t} ORDER BY id")] for t in tables}


def test_owner_who_only_looks_changes_nothing(new_client, picture):
    owner = network(new_client, "Лесная", "Мира")
    audit(owner, no=(3, 6), send=True)
    audit(owner, point=2, no=(11,))
    start(owner, 2)
    shift = login(new_client, "lesnaya")
    shift.post("/my/tasks/1", files=picture)
    before = dump()
    looks = ["/app", "/app/points/1", "/app/points/2", "/app/tasks/1", "/app/tasks/2", "/app/audits/1/result", "/app/audits/1/review",
             "/app/audits/2/result", "/app/audits/3/1", "/app/audits/3/finish", "/app/checklist/items/1", "/app/me", "/app/start",
             "/r/" + one("SELECT report_token FROM audits WHERE id=1")[0]]
    for path in looks + looks:
        assert owner.get(path).status_code == 200, path
    for path in ("/my", "/my/audits/1", "/my/tasks/2", "/my/tasks/1"):
        assert shift.get(path).status_code == 200, path
    assert dump() == before
    invariants()


def test_one_phone_for_three_shifts(clock, new_client, picture):
    """Телефон в пекарне общий: смены выходят и заходят, работа переходит дальше."""
    owner = network(new_client, "Лесная")
    audit(owner, no=(6, 11, 18), send=True)
    phone = new_client()
    for shift_number, task in enumerate(tasks(), 1):
        page = phone.post("/login", data={"email": "Лесная", "password": "smena-hleb-3 "})
        assert page.url.path == "/my" and f"Осталось исправить: {4 - shift_number} из 3" in page.text
        phone.post(f"/my/tasks/{task['id']}", files=picture)
        assert phone.post("/logout").url.path == "/enter"
        assert phone.get("/my").url.path == "/login" and phone.get(f"/my/tasks/{task['id']}").url.path == "/login"
    assert statuses() == ["review"] * 3 and not rows("SELECT 1 FROM sessions s JOIN users u ON u.id=s.user_id WHERE u.role='staff'")
    invariants()


def test_nobody_logged_out_for_two_weeks(new_client, picture):
    owner = network(new_client, "Лесная")
    audit(owner, no=(6,), send=True)
    shift = login(new_client, "lesnaya")
    write("UPDATE sessions SET expires_at='2000-01-01' WHERE user_id=(SELECT user_id FROM points)")
    page = shift.post("/my/tasks/1", files=picture)
    assert page.url.path == "/login" and "не сохранилось" in page.text and statuses() == ["open"]
    assert not rows("SELECT * FROM photos WHERE task_id=1")
    shift.post("/login", data={"email": "lesnaya", "password": "smena-hleb-3"})
    shift.post("/my/tasks/1", files=picture)
    assert statuses() == ["review"]
    invariants()


def test_everything_in_the_wrong_order(new_client, picture):
    owner = network(new_client, "Лесная")
    audit_id = start(owner)
    base = f"/app/audits/{audit_id}"
    assert "Не закончено" in owner.post(base + "/finish").text  # сразу «Завершить»
    assert "Сначала завершите" in owner.post(base + "/send").text  # сразу «Отправить»
    assert owner.get(base + "/result").url.path == base + "/finish"
    owner.post(base + "/20", data={"answer": "yes"})  # с конца
    assert owner.get(base + "/20").status_code == 200
    owner.post(base + "/6", data={"answer": "no"})
    fill(audit_id, no=(6,))
    owner.post(base + "/finish")
    owner.post(base + "/finish")
    owner.post(base + "/6", data={"answer": "yes"})  # передумал после завершения
    assert one("SELECT answer FROM audit_items WHERE pos=6")[0] == "no"
    assert "удалить её нельзя" in owner.post(base + "/delete").text
    shift = login(new_client, "lesnaya")
    assert shift.get("/my/tasks/1").status_code == 404  # ещё не отправили
    assert shift.post("/my/tasks/1", files=picture).status_code == 404
    assert "пока нечего" in owner.post("/app/tasks/1/accept").text  # принять без фото
    assert "и так в пекарне" in owner.post("/app/tasks/1/reopen", data={"comment": "x"}).text
    assert owner.get("/app/audits/1/review").url.path == base + "/result"
    owner.post(base + "/send")
    owner.post(base + "/send")
    shift.post("/my/tasks/1", files=picture)
    owner.post("/app/tasks/1/accept")
    assert "Уже принято" in owner.post("/app/tasks/1/accept").text
    assert "уже принял" in shift.post("/my/tasks/1", files=picture).text
    assert statuses() == ["closed"] and len(rows("SELECT * FROM photos")) == len(rows("SELECT * FROM audit_items WHERE need_photo=1")) + 1
    invariants()


def test_bakery_forgot_the_password(new_client, picture):
    owner = network(new_client, "Лесная")
    audit(owner, no=(6,), send=True)
    old = login(new_client, "lesnaya")
    phone = new_client()
    for wrong in ("smena-hleb-4", "hleb-smena-3", "lesnaya-2026"):
        page = phone.post("/login?as=staff", data={"email": "lesnaya", "password": wrong})
        assert page.status_code == 400 and "не подходят" in page.text
    owner.post("/app/points/1/password", data={"password": "novaya-bulka-5"})
    assert old.get("/my").url.path == "/login"
    assert phone.post("/login", data={"email": "lesnaya", "password": "smena-hleb-3"}).status_code == 400
    page = phone.post("/login", data={"email": "lesnaya", "password": "novaya-bulka-5"})
    assert page.url.path == "/my" and "Осталось исправить: 1 из 1" in page.text
    invariants()


def test_guessing_the_password_stops_and_the_owner_still_works(new_client):
    owner = network(new_client, "Лесная")
    phone = new_client()
    codes = [phone.post("/login", data={"email": "lesnaya", "password": f"ne-tot-parol-{n}"}).status_code for n in range(10)]
    assert codes == [400] * 8 + [429] * 2
    assert phone.post("/login", data={"email": "lesnaya", "password": "smena-hleb-3"}).status_code == 429
    assert owner.get("/app").status_code == 200
    for limit in guard.ALL:  # прошли четверть часа
        limit.seen.clear()
    assert phone.post("/login", data={"email": "lesnaya", "password": "smena-hleb-3"}).url.path == "/my"


def test_newcomer_without_a_single_bakery(new_client):
    """Зарегистрировался и ничего не добавил: ни один адрес не тупик."""
    client = new_client()
    client.post("/signup", data={"company": "Хлеб", "name": "Анна", "email": "new@example.com", "password": "anna-hleb-2"})
    for path in ("/app", "/app/start", "/login", "/login?as=staff"):
        assert client.get(path).url.path == "/app/start", path
    assert "Добавить пекарню" in client.get("/app/start").text and "Готово" not in client.get("/app/start").text
    assert client.get("/app/me").status_code == 200
    assert client.get("/app/points/1").status_code == 404
    assert client.post("/app/audits", data={"point_id": 1, "template_id": 1}).status_code == 404
    assert client.post("/app/start/done").url.path == "/app/checklist"  # ключа ИИ в тестах нет
    assert client.get("/app").url.path == "/app/start"  # пекарен всё ещё нет
    add_point(client, "Лесная")
    assert client.get("/app").url.path == "/app" and "Всё готово, можно проверять" in client.get("/app").text
    invariants()


def test_newcomer_presses_done_without_a_bakery_twice(new_client):
    client = new_client()
    client.post("/signup", data={"company": "Хлеб", "name": "Анна", "email": "new@example.com", "password": "anna-hleb-2"})
    client.post("/app/start/done")
    client.post("/app/start/done")
    client.post("/app/templates/bakery")
    assert one("SELECT COUNT(*) FROM templates")[0] == 1


@pytest.mark.parametrize("typed", ["LESNAYA", "  Лесная  ", "ЛЕСНАЯ"])
def test_shift_types_the_bakery_as_it_comes(new_client, typed):
    network(new_client, "Лесная")
    assert new_client().post("/login", data={"email": typed, "password": "smena-hleb-3"}).url.path == "/my"


def test_one_browser_two_roles(new_client, picture):
    """Управляющий на своём телефоне зашёл за пекарню, а вторая вкладка проверяющего осталась открытой."""
    owner = network(new_client, "Лесная")
    audit_id = start(owner)
    owner.post("/logout")
    owner.post("/login", data={"email": "lesnaya", "password": "smena-hleb-3"})
    page = owner.post(f"/app/audits/{audit_id}/1", data={"answer": "yes"})
    assert page.url.path == "/my" and "не сохранилось" in page.text
    assert one("SELECT answer FROM audit_items WHERE pos=1")[0] is None
    owner.post("/logout")
    owner.post("/login", data={"email": "a@example.com", "password": "anna-hleb-2"})
    owner.post(f"/app/audits/{audit_id}/1", data={"answer": "yes"})
    assert one("SELECT answer FROM audit_items WHERE pos=1")[0] == "yes"
    invariants()


def test_two_checkers_devices_on_one_check(new_client):
    """Телефон и ноутбук одной Анны: второй продолжает ту же проверку, а не заводит новую."""
    phone = network(new_client, "Лесная")
    laptop = new_client()
    laptop.post("/login", data={"email": "a@example.com", "password": "anna-hleb-2"})
    audit_id = start(phone)
    phone.post(f"/app/audits/{audit_id}/1", data={"answer": "yes"})
    assert start(laptop) == audit_id
    laptop.post(f"/app/audits/{audit_id}/1", data={"answer": "no", "comment": "грязно"})
    fill(audit_id, no=(1,))
    write("UPDATE audit_items SET comment='грязно' WHERE pos=1")
    laptop.post(f"/app/audits/{audit_id}/finish")
    page = phone.post(f"/app/audits/{audit_id}/1", data={"answer": "yes"})
    assert "уже завершена" in page.text and tasks()[0]["details"] == "грязно"
    invariants()


def test_password_change_in_the_middle_of_a_check(new_client):
    phone = network(new_client, "Лесная")
    laptop = new_client()
    laptop.post("/login", data={"email": "a@example.com", "password": "anna-hleb-2"})
    audit_id = start(phone)
    laptop.post("/app/me/password", data={"current": "anna-hleb-2", "password": "bulka-svezhaya-7"})
    page = phone.post(f"/app/audits/{audit_id}/1", data={"answer": "yes"})
    assert page.url.path == "/login" and "не сохранилось" in page.text
    phone.post("/login", data={"email": "a@example.com", "password": "bulka-svezhaya-7"})
    assert "Продолжить: Лесная" in phone.get("/app").text
