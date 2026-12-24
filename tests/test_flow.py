"""Сквозной сценарий через настоящие страницы, как в браузере."""
from datetime import datetime, timedelta

import pytest

from app import bakery, config, db, service


def today():
    """Сегодня в пекарне. По часам компьютера ночью выходил бы другой день."""
    return service.local_now("Europe/Moscow").date()


def register(client, email="a@example.com", point="Лесная"):
    page = client.post("/signup", data={"company": "Хлеб", "name": "Анна", "email": email, "password": "anna-hleb-2"})
    assert page.url.path == "/app/start"
    client.post("/app/points", data={"name": point, "password": "smena-hleb-3"})
    client.post("/app/templates/bakery")


def enter(client, email, password="hleb-sol-7"):
    client.post("/logout")
    return client.post("/login", data={"email": email, "password": password})


def one(sql, *args):
    con = db.connect()
    try:
        return con.execute(sql, args).fetchone()
    finally:
        con.close()


def rows(sql, *args):
    con = db.connect()
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


def write(sql, *args):
    con = db.connect()
    try:
        con.execute(sql, args)
        con.commit()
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


def test_two_people_from_check_to_confirmation(new_client, picture):
    """Проверяющий находит просрочку, пекарня исправляет под своим входом, проверяющий подтверждает."""
    client, staff = new_client(), new_client()
    register(client)
    page = staff.post("/login", data={"email": "lesnaya", "password": "smena-hleb-3"})
    assert page.url.path == "/my" and "Всё исправлено" in page.text

    base = pass_audit(client, picture, today() - timedelta(days=5))
    result = client.post(base + "/finish")
    assert ">50<" in result.text and "Есть опасное нарушение" in result.text and "Отправить в пекарню" in result.text
    client.post(base + "/finish")
    assert one("SELECT COUNT(*) FROM tasks")[0] == 2
    assert "Всё исправлено" in staff.get("/my").text and staff.get("/my/tasks/1").status_code == 404  # ещё не отправлено
    assert "Проверка закончена" in client.post(base + "/send").text

    assert "Осталось исправить: 2 из 2" in staff.get("/my").text
    assert "Замечаний: 2" in staff.get("/my/audits/1").text
    assert "просрочено на 5 дней" in staff.get("/my/tasks/1").text
    assert "не похоже на фото" in staff.post("/my/tasks/1", files={"photo": ("x.jpg", b"not a photo", "image/jpeg")}).text
    assert staff.post("/my/tasks/1", files=picture).url.path == "/my/tasks/2"
    done = staff.post("/my/tasks/2", files=picture).text
    assert "ждём подтверждения" in done and ">Было</small>50" in done and ">Будет</small>100" in done

    assert "Исправлено, подтвердите" in client.get("/app").text
    assert client.get("/app/audits/1/review").url.path == "/app/tasks/1"
    assert client.post("/app/tasks/1/reopen", data={"comment": "не видно полку"}).url.path == "/app/tasks/2"
    assert "не видно полку" in staff.get("/my/audits/1").text and "Вернули на доработку: 1" in staff.get("/my").text
    client.post("/app/tasks/2/accept")
    staff.post("/my/tasks/1", files=picture)
    end = client.post("/app/tasks/1/accept").text
    assert "Всё исправлено" in end and ">Стало</small>100" in end
    assert "Всё принято" in staff.get("/my/audits/1").text
    report = new_client().get("/r/" + one("SELECT report_token FROM audits")[0]).text
    assert "50 из 100" in report and "С принятыми исправлениями: 100" in report
    assert one("SELECT COUNT(*) FROM events WHERE type IN ('signup','first_template','first_audit','first_task','first_closed_task')")[0] == 5


def test_fresh_products_give_full_score(new_client, picture):
    client = new_client()
    register(client)
    base = pass_audit(client, picture, today() + timedelta(days=30))
    assert "Замечаний нет" in client.post(base + "/finish").text
    assert one("SELECT score FROM audits")[0] == 100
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
    assert stranger.get("/r/nope").status_code == 404
    assert new_client().get("/app").url.path == "/login"


def test_ready_network_is_filled(new_client, monkeypatch):
    """Заполненная сеть появляется один раз, в ней проверяющий и вход у каждой пекарни."""
    monkeypatch.setattr(config, "READY_PASSWORD", "hleb-sol-7")
    client, staff = new_client(), new_client()
    assert one("SELECT COUNT(*) FROM users")[0] == 6 and one("SELECT COUNT(*) FROM companies")[0] == 1
    page = enter(client, bakery.READY_CHECKER)
    assert page.url.path == "/app" and page.text.index("Лесная, 4") < page.text.index("Южный рынок")
    assert "Просрочено задач: 1" in page.text and client.get("/login?as=staff").url.path == "/app"
    assert enter(staff, bakery.READY_STAFF).url.path == "/my"
    report = one("SELECT report_token FROM audits WHERE score=62")
    assert "просрочено на 1 день" in client.get("/r/" + report[0]).text.lower()


def test_no_ready_network_without_password(new_client):
    new_client()
    assert one("SELECT COUNT(*) FROM companies")[0] == 0


def test_first_screen_leads_to_both_entrances(new_client):
    client = new_client()
    page = client.get("/enter").text
    assert 'href="/login?as=checker"' in page and 'href="/login?as=staff"' in page and "емо" not in page and "Войти" not in page
    assert "Вход для проверяющего" in client.get("/login?as=checker").text
    assert "Вход для пекарни" in client.post("/login?as=staff", data={"email": "x@example.com", "password": "x"}).text


def test_health(new_client):
    assert new_client().get("/health").json() == {"status": "ok"}


def test_checker_changes_due_time(new_client):
    """Негодный срок не принимаем, а остальное человек набрал не зря."""
    client, chosen = new_client(), f"{datetime.now() + timedelta(days=30):%Y-%m-%d}T10:30"
    register(client)
    client.post("/app/audits", data={"point_id": 1, "template_id": 1})
    page = client.post("/app/audits/1/1", data={"answer": "no", "due_at": "2020-01-01T10:00"})
    assert "срок уже прошёл" in page.text and tuple(one("SELECT answer, due_at FROM audit_items WHERE audit_id=1 AND pos=1")) == ("no", None)
    client.post("/app/audits/1/1", data={"answer": "no", "due_at": chosen})
    for pos in range(2, 21):
        client.post(f"/app/audits/1/{pos}", data={"answer": "na"})
    client.post("/app/audits/1/finish")
    assert one("SELECT due_at FROM tasks")[0] == chosen


def test_point_without_an_entrance_gets_one(new_client):
    """Пекарня без входа: замечания не уходят в пустоту, вход можно создать, логин не повторяется."""
    client, second = new_client(), new_client()
    register(client)
    register(second, "b@example.com")
    logins = [r["login"] for r in rows("SELECT login FROM point_list")]
    assert logins[0] == "lesnaya" and logins[1].startswith("lesnaya-") and len(set(logins)) == 2

    write("UPDATE points SET user_id=NULL WHERE id=1")
    client.post("/app/audits", data={"point_id": 1, "template_id": 1})
    client.post("/app/audits/1/1", data={"answer": "no"})
    for pos in range(2, 21):
        client.post(f"/app/audits/1/{pos}", data={"answer": "na"})
    client.post("/app/audits/1/finish")
    assert "нет входа" in client.post("/app/audits/1/send").text
    assert "Создать вход" in client.get("/app/points/1").text
    assert "от 8 знаков" in client.post("/app/points/1/password", data={"password": "123"}).text
    client.post("/app/points/1/password", data={"password": "bulka-s-9"})
    assert "Проверка закончена" in client.post("/app/audits/1/send").text
    login = one("SELECT login FROM point_list WHERE id=1")[0]
    assert "Осталось исправить: 1 из 1" in enter(new_client(), login, "bulka-s-9").text


def test_new_password_closes_old_entrances(new_client):
    """Сотрудник уволился: пароль сменили, и его телефон больше ничего не показывает."""
    owner, shift, stranger = new_client(), new_client(), new_client()
    register(owner)
    register(stranger, "b@example.com")
    assert enter(shift, "lesnaya", "smena-hleb-3").url.path == "/my"
    assert stranger.post("/app/points/1/password", data={"password": "vzlom-hleb-5"}).status_code == 404
    assert shift.get("/my").url.path == "/my"
    owner.post("/app/points/1/password", data={"password": "bulka-s-9"})
    assert shift.get("/my").url.path == "/login"
    assert "не подходят" in enter(shift, "lesnaya", "smena-hleb-3").text
    assert enter(shift, "Lesnaya ", "bulka-s-9").url.path == "/my"


def test_roles_do_not_mix(new_client, picture, monkeypatch):
    """У каждой роли свой вход: чужие страницы, задачи и учётки закрыты."""
    monkeypatch.setattr(config, "READY_PASSWORD", "hleb-sol-7")
    client, stranger = new_client(), new_client()
    enter(client, bakery.READY_CHECKER)
    task = one("SELECT * FROM task_list WHERE status='open' AND account_id=(SELECT id FROM users WHERE email='mira-18')")
    assert "снять фото" not in client.get(f"/app/tasks/{task['id']}").text
    assert client.get("/my").url.path == "/app"
    assert "пока нечего" in client.post(f"/app/tasks/{task['id']}/accept").text

    assert enter(client, "mira-18").url.path == "/my"
    assert "снять фото" in client.get(f"/my/tasks/{task['id']}").text
    assert client.get("/app").url.path == client.post(f"/app/tasks/{task['id']}/accept").url.path == "/my"
    enter(client, "vokzalnaya")
    assert client.get(f"/my/tasks/{task['id']}").status_code == 404
    assert client.post(f"/my/tasks/{task['id']}", files=picture).status_code == 404

    register(stranger, "c@example.com")
    assert stranger.get(f"/app/tasks/{task['id']}").status_code == 404
    assert "не подходят" in enter(new_client(), bakery.READY_STAFF, "x").text
    assert one("SELECT status FROM tasks WHERE id=?", task["id"])[0] == "open"


@pytest.mark.parametrize("ai", [True, False])
def test_new_network_is_set_up_step_by_step(new_client, monkeypatch, ai):
    """Регистрация, пекарни со входом, первая проверка. Без пекарен дальше не пускаем."""
    client = new_client()
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-test" if ai else "")
    assert 'href="/signup"' in client.get("/enter").text
    client.post("/signup", data={"company": "Хлеб", "name": "Пётр", "email": "p@example.com", "password": "anna-hleb-2"})
    assert client.get("/app").url.path == "/app/start"
    assert "Напишите название" in client.post("/app/points", data={"name": " ", "password": "smena-hleb-3", "start": "1"}).text
    assert "от 8 знаков" in client.post("/app/points", data={"name": "Лесная", "password": "1", "start": "1"}).text
    assert one("SELECT COUNT(*) FROM users WHERE role='staff'")[0] == 0  # ничего не записалось наполовину
    for name, login in (("Лесная, 4", "lesnaya-4"), ("ул. Щорса 7/1", "ul-schorsa-7-1"), ("«»", "pekarnya")):
        page = client.post("/app/points", data={"name": name, "password": "smena-hleb-3", "start": "1"})
        assert page.url.path == "/app/start" and f"Логин: {login}<" in page.text and "Готово" in page.text

    page = client.post("/app/start/done")
    if ai:
        assert page.url.path == "/app/checklist/about" and "Взять готовый на 20 пунктов" in page.text
    else:  # ключа нет: сразу кнопки «Что у вас есть», обещать чтение рассказа нечестно
        assert page.url.path == "/app/checklist" and "Что у вас есть" in page.text and "ИИ" not in page.text
    assert client.post("/app/start/done").url.path == "/app"  # второе нажатие
    assert "Всё готово, можно проверять" in client.get("/app").text
    assert one("SELECT COUNT(*) FROM templates")[0] == 1


def test_no_twins_and_no_simple_passwords(new_client):
    """Вторая учётка на ту же почту, вторая такая же пекарня и пароль вроде 12345678 не проходят."""
    client, again = new_client(), new_client()
    register(client)
    page = again.post("/signup", data={"company": "Ещё", "name": "Анна", "email": " A@Example.com ", "password": "anna-hleb-2"})
    assert page.status_code == 400 and "уже есть учётка" in page.text and one("SELECT COUNT(*) FROM companies")[0] == 1
    assert "уже есть" in client.post("/app/points", data={"name": " ЛЕСНАЯ ", "password": "smena-hleb-3"}).text
    assert one("SELECT COUNT(*) FROM points")[0] == 1
    for simple in ("12345678", "20261223", "qwerty12", "Password1", "aaaaaaab"):
        page = again.post("/signup", data={"company": "Х", "name": "О", "email": "o@example.com", "password": simple})
        assert "легко подобрать" in page.text, simple
        assert "легко подобрать" in client.post("/app/points", data={"name": "Новая", "password": simple}).text
    assert one("SELECT COUNT(*) FROM users")[0] == 2


# --- на чём споткнулся живой человек при первой проверке ---

def start(client):
    register(client)
    client.post("/app/audits", data={"point_id": 1, "template_id": 1})


def test_date_is_read_only_where_it_is_asked(new_client, picture, monkeypatch):
    """Фото витрины включало «Читаю дату», и с вопроса было не уйти."""
    from app import reader
    client = new_client()
    start(client)
    monkeypatch.setattr(reader, "enabled", lambda: True)
    monkeypatch.setattr(reader, "read", lambda _: 1 / 0)
    pos = one("SELECT pos FROM audit_items WHERE need_photo=1 AND kind!='expiry'")[0]
    assert "Читаю дату" not in client.post(f"/app/audits/1/{pos}/photo", files=picture).text
    assert client.post(f"/app/audits/1/{pos}/read").status_code == 200


def test_photo_after_yes_answers_the_question(new_client, picture):
    client = new_client()
    start(client)
    pos = one("SELECT pos FROM audit_items WHERE need_photo=1 AND kind!='expiry'")[0]
    page = client.post(f"/app/audits/1/{pos}", data={"answer": "yes"}, files=picture)
    assert page.url.path == f"/app/audits/1/{pos + 1}"
    assert one("SELECT answer FROM audit_items WHERE pos=?", pos)[0] == "yes" and one("SELECT COUNT(*) FROM photos")[0] == 1


def test_fixing_one_answer_returns_to_the_list(new_client):
    client = new_client()
    start(client)
    for pos in range(1, 21):
        page = client.post(f"/app/audits/1/{pos}", data={"answer": "na"})
        assert page.url.path == ("/app/audits/1/finish" if pos == 20 else f"/app/audits/1/{pos + 1}")
    assert client.post("/app/audits/1/3", data={"answer": "yes"}).url.path == "/app/audits/1/finish"


def test_done_keeps_the_typed_bakery(new_client):
    client = new_client()
    register(client)
    assert client.post("/app/start/done", data={"name": "Мира, 18", "password": "mira-hleb-4"}).url.path == "/app"
    assert [r["name"] for r in rows("SELECT name FROM points ORDER BY id")] == ["Лесная", "Мира, 18"]
    assert "Напишите название" in client.post("/app/start/done", data={"password": "mira-hleb-4"}).text
    client.post("/app/start/done", data={"name": "", "password": ""})
    assert one("SELECT COUNT(*) FROM points")[0] == 2


def test_bakery_enters_by_its_name(new_client):
    client = new_client()
    register(client, point="Лесная, 4")
    assert enter(client, "Лесная, 4", "smena-hleb-3").url.path == "/my"
    assert enter(client, "lesnaya-4", "smena-hleb-3").url.path == "/my"


def test_person_chooses_which_bakery_to_check(new_client):
    client = new_client()
    register(client)
    assert "Какую пекарню проверить?" not in client.get("/app").text
    client.post("/app/points", data={"name": "Мира, 18", "password": "mira-hleb-4"})
    page = client.get("/app").text
    assert "Какую пекарню проверить?" in page and "2 пекарни" in page
    client.post("/app/audits", data={"point_id": 2, "template_id": 1})
    assert one("SELECT point_id FROM audits")[0] == 2


def test_main_screen_counts_accepted_fixes(new_client, picture):
    """Исправления приняты: главный экран показывает пекарню такой, какая она сейчас."""
    client, staff = new_client(), new_client()
    register(client)
    base = pass_audit(client, picture, today() - timedelta(days=5))
    client.post(base + "/finish")
    client.post(base + "/send")
    assert ">50" in client.get("/app").text and "Одна пекарня требует внимания" in client.get("/app").text
    enter(staff, "lesnaya", "smena-hleb-3")
    staff.post("/my/tasks/1", files=picture)
    client.post("/app/tasks/1/accept")
    assert ">75<small>было 50" in client.get("/app").text
    staff.post("/my/tasks/2", files=picture)
    client.post("/app/tasks/2/accept")
    page = client.get("/app").text
    assert ">100<small>было 50" in page and "Срочных проблем нет" in page
    assert "С исправлениями 100" in client.get("/app/points/1").text
    client.post("/app/tasks/2/reopen", data={"comment": "снова просрочка"})
    assert ">75<small>было 50" in client.get("/app").text


def test_old_ready_checklist_is_replaced(new_client):
    client = new_client()
    register(client)
    old = [("Вход и зал чистые, столы протёрты", 5), ("Своё", 5)]
    write("DELETE FROM template_items WHERE pos>2")
    for pos, (question, points) in enumerate(old, 1):
        write("UPDATE template_items SET question=?, points=? WHERE pos=?", question, points, pos)
    bakery.refresh_checklists()
    assert one("SELECT COUNT(*) FROM template_items")[0] == 2  # свой чек-лист не трогаем
    first = [r["question"] for r in rows("SELECT question FROM template_items ORDER BY pos")]
    bakery._FIRST_VERSION, was = bakery.fingerprint(first), bakery._FIRST_VERSION
    try:
        bakery.refresh_checklists()
    finally:
        bakery._FIRST_VERSION = was
    assert one("SELECT COUNT(*) FROM template_items")[0] == 20
