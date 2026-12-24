"""Люди делают не то, что задумано: выходят в соседней вкладке, жмут «назад», начинают вчера, заканчивают сегодня."""
from datetime import datetime, timedelta

import pytest

from app import config, db, drafter, main, reader, service
from tests.test_flow import enter, one, register, rows, today


def write(sql, *args):
    con = db.connect()
    con.execute(sql, args)
    con.commit()
    con.close()


def answer_all(client, audit=1, **special):
    for pos in range(1, 21):
        client.post(f"/app/audits/{audit}/{pos}", data=special.get(f"q{pos}", {"answer": "na"}))


def begin(client):
    register(client)
    client.post("/app/audits", data={"point_id": 1, "template_id": 1})


@pytest.fixture
def later(monkeypatch):
    """Часы пекарни уходят вперёд."""
    real = service.local_now
    return lambda **shift: monkeypatch.setattr(service, "local_now", lambda tz: real(tz) + timedelta(**shift))


def test_started_check_is_continued_not_doubled(new_client):
    client = new_client()
    begin(client)
    client.post("/app/audits/1/1", data={"answer": "yes"})
    page = client.get("/app/points/1").text
    assert "Продолжить проверку" in page and "Отмечено: 1 из 20" in page and "Начать проверку" not in page
    assert client.post("/app/audits", data={"point_id": 1, "template_id": 1}).url.path == "/app/audits/1/2"
    assert one("SELECT COUNT(*) FROM audits")[0] == 1
    assert "отмечено 1 из 20" in client.get("/app").text


def test_accidental_check_can_be_deleted_but_finished_cannot(new_client, picture):
    client, stranger = new_client(), new_client()
    begin(client)
    register(stranger, "b@example.com", "Мира")
    client.post("/app/audits/1/2/photo", files=picture)
    assert stranger.post("/app/audits/1/delete").status_code == 404
    assert client.post("/app/audits/1/delete").url.path == "/app"
    assert one("SELECT COUNT(*) FROM audits")[0] == 0 and list((config.DATA_DIR / "photos").iterdir()) == []
    client.post("/app/audits", data={"point_id": 1, "template_id": 1})
    number = one("SELECT id FROM audits")[0]
    answer_all(client, number)
    client.post(f"/app/audits/{number}/finish")
    assert "уже завершена" in client.post(f"/app/audits/{number}/delete").text
    assert one("SELECT COUNT(*) FROM audits")[0] == 1


def test_every_question_has_a_way_out(new_client):
    client = new_client()
    begin(client)
    assert "Выйти, отметки сохранятся" in client.get("/app/audits/1/12").text
    assert "Продолжить позже" in client.get("/app/audits/1/finish").text


def test_lost_action_is_explained(new_client):
    client = new_client()
    begin(client)
    client.post("/logout")
    page = client.post("/app/audits/1/3", data={"answer": "no", "comment": "крошки"})
    assert page.url.path == "/login" and "последнее действие не сохранилось" in page.text
    assert "не сохранилось" not in client.get("/app").text  # просто открыл страницу, ничего не терял
    enter(client, "lesnaya", "smena-hleb-3")
    page = client.post("/app/audits/1/3", data={"answer": "no"})
    assert page.url.path == "/my" and "под другой учёткой" in page.text


def test_already_signed_in_as_someone_else(new_client):
    client = new_client()
    register(client)
    page = client.get("/login?as=staff")
    assert page.url.path == "/app" and "сначала выйдите" in page.text
    assert "сначала выйдите" not in client.get("/login?as=checker").text


def test_overdue_tasks_are_not_quiet(new_client, later):
    client = new_client()
    begin(client)
    answer_all(client, q1={"answer": "no"})
    client.post("/app/audits/1/finish")
    client.post("/app/audits/1/send")
    assert "Срочных проблем нет" in client.get("/app").text
    later(days=5)
    page = client.get("/app").text
    assert "Одна пекарня требует внимания" in page and "Просрочено задач: 1" in page


def test_product_expires_while_the_check_is_open(new_client, picture, later):
    client = new_client()
    begin(client)
    pos = one("SELECT pos FROM audit_items WHERE kind='expiry'")[0]
    client.post(f"/app/audits/1/{pos}/photo", files=picture)
    client.post(f"/app/audits/1/{pos}/expiry", data={"product": "Торт", "use_by": (today() + timedelta(days=1)).isoformat()})
    assert one("SELECT answer FROM audit_items WHERE pos=?", pos)[0] == "yes"
    for n in range(1, 21):
        if n != pos:
            client.post(f"/app/audits/1/{n}", data={"answer": "na"})
    later(days=3)
    client.post("/app/audits/1/finish")
    assert one("SELECT score FROM audits")[0] == 75
    task = one("SELECT details, due_at FROM tasks")
    assert "торт: просрочено на 2 дня" in task["details"].lower() and datetime.fromisoformat(task["due_at"]) > service.local_now("Europe/Moscow")


def test_late_sending_gives_a_new_deadline(new_client, later):
    client = new_client()
    begin(client)
    due = (service.local_now("Europe/Moscow") + timedelta(hours=3)).isoformat(timespec="minutes")
    far = (service.local_now("Europe/Moscow") + timedelta(days=40)).isoformat(timespec="minutes")
    answer_all(client, q1={"answer": "no", "due_at": due}, q3={"answer": "no", "due_at": far})
    client.post("/app/audits/1/finish")
    assert [r["due_at"] for r in rows("SELECT due_at FROM tasks ORDER BY id")][0] == due
    later(days=2)
    client.post("/app/audits/1/send")
    first, second = (r["due_at"] for r in rows("SELECT due_at FROM tasks ORDER BY id"))
    assert datetime.fromisoformat(first) > service.local_now("Europe/Moscow") and second == far


def test_person_was_faster_than_ai(new_client, picture, monkeypatch):
    client = new_client()
    begin(client)
    pos = one("SELECT pos FROM audit_items WHERE kind='expiry'")[0]
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "подмена")
    client.post(f"/app/audits/1/{pos}/photo", files=picture)
    here, good = f"/app/audits/1/{pos}", (today() + timedelta(days=9)).isoformat()

    def slow(_):
        client.post(here + "/expiry", data={"product": "Молоко", "use_by": good})  # человек не дождался
        return reader.Result("ok", label=service.Label(use_by="2026-01-01"), product="Молоко")

    monkeypatch.setattr(reader, "read", slow)
    client.post(here + "/read")
    assert [tuple(r) for r in rows("SELECT product, source FROM expiry_reads")] == [("Молоко", "person")]
    assert one("SELECT answer FROM audit_items WHERE pos=?", pos)[0] == "yes" and one("SELECT status FROM ai_reads")[0] == "late"


def test_wrong_product_is_chosen_by_name(new_client, picture):
    client = new_client()
    begin(client)
    pos = one("SELECT pos FROM audit_items WHERE kind='expiry'")[0]
    for product, days in (("Молоко", -1), ("Сливки", 5)):
        client.post(f"/app/audits/1/{pos}/photo", files=picture)
        client.post(f"/app/audits/1/{pos}/expiry", data={"product": product, "use_by": (today() + timedelta(days=days)).isoformat()})
    page = client.get(f"/app/audits/1/{pos}").text
    assert "Что убрать?" in page and page.count("<span class=\"mut\">Убрать</span>") == 2
    client.post(f"/app/audits/1/{pos}/expiry/1/delete")
    assert one("SELECT product FROM expiry_reads")[0] == "Сливки" and one("SELECT answer FROM audit_items WHERE pos=?", pos)[0] == "yes"


def test_changed_mind_leaves_no_comment(new_client):
    client = new_client()
    begin(client)
    client.post("/app/audits/1/1", data={"answer": "no", "comment": "крошки"})
    client.post("/app/audits/1/1", data={"answer": "yes", "comment": "крошки"})
    assert one("SELECT comment FROM audit_items WHERE pos=1")[0] == ""


def test_bad_photo_does_not_eat_the_comment(new_client):
    client = new_client()
    begin(client)
    page = client.post("/app/audits/1/1", data={"answer": "no", "comment": "крошки"}, files={"photo": ("a.jpg", b"text", "image/jpeg")})
    assert page.url.path == "/app/audits/1/1" and "не похоже на фото. Отметка и комментарий сохранены" in page.text
    assert tuple(one("SELECT answer, comment FROM audit_items WHERE pos=1")) == ("no", "крошки")


def test_bakery_replaces_a_wrong_photo(new_client, picture):
    client, shift = new_client(), new_client()
    begin(client)
    answer_all(client, q1={"answer": "no"})
    client.post("/app/audits/1/finish")
    client.post("/app/audits/1/send")
    enter(shift, "lesnaya", "smena-hleb-3")
    shift.post("/my/tasks/1", files=picture)
    seen = one("SELECT id FROM photos")[0]
    shift.post("/my/tasks/1", files=picture)
    assert one("SELECT COUNT(*) FROM photos")[0] == 1 and one("SELECT id FROM photos")[0] != 0
    write("UPDATE photos SET id=id+50")  # новое фото получило другой номер
    assert "другое фото" in client.post("/app/tasks/1/accept", data={"photo": seen}).text
    assert one("SELECT status FROM tasks")[0] == "review"
    client.post("/app/tasks/1/accept", data={"photo": one("SELECT id FROM photos")[0]})
    assert one("SELECT status FROM tasks")[0] == "closed"
    assert "Уже принято" in client.post("/app/tasks/1/accept").text
    assert "уже принял" in shift.post("/my/tasks/1", files=picture).text


def test_night_in_moscow_is_already_tomorrow():
    assert main.short_date("2026-12-23T21:01:00+00:00") == "24.12.2026"
    assert main.short_date("2026-12-23T21:01:00+00:00", "Asia/Vladivostok") == "24.12.2026"
    assert main.short_date("2026-12-24T23:30:00+00:00", "Asia/Vladivostok") == "25.12.2026"
    assert main.short_date("2026-12-24T23:59") == "24.12.2026"  # срок годности уже местный


def test_bakery_lives_in_its_own_time_zone(new_client):
    client = new_client()
    register(client)
    for name, tz in (("Восток", "Asia/Vladivostok"), ("Мимо", "../../etc/passwd"), ("Пусто", ""), ("Чушь", "Луна/Море")):
        client.post("/app/points", data={"name": name, "password": "smena-hleb-3", "tz": tz})
    assert [r["tz"] for r in rows("SELECT tz FROM points ORDER BY id")] == ["Europe/Moscow", "Asia/Vladivostok"] + ["Europe/Moscow"] * 3


def test_bakery_is_renamed_and_login_stays(new_client):
    client, stranger = new_client(), new_client()
    register(client)
    register(stranger, "b@example.com", "Мира")
    client.post("/app/points", data={"name": "Парк", "password": "smena-hleb-3"})
    assert "Лесная, 4" in client.post("/app/points/1/name", data={"name": "  Лесная,   4 "}).text
    assert tuple(one("SELECT name, login FROM point_list WHERE id=1")) == ("Лесная, 4", "lesnaya")
    assert "уже есть" in client.post("/app/points/1/name", data={"name": "парк"}).text
    assert "Напишите название" in client.post("/app/points/1/name", data={"name": " "}).text
    assert stranger.post("/app/points/1/name", data={"name": "Взлом"}).status_code == 404


def test_space_after_password_and_kept_name(new_client):
    client = new_client()
    register(client)
    client.post("/app/points", data={"name": "Парк", "password": "smena-hleb-3 "})
    assert enter(client, "park", "smena-hleb-3").url.path == "/my"
    assert enter(client, "park", "smena-hleb-3 ").url.path == "/my"
    enter(client, "a@example.com", "anna-hleb-2")
    assert 'value="Мира, 18"' in client.post("/app/points", data={"name": "Мира, 18", "password": "1", "start": "1"}).text


def test_huge_request_returns_to_the_same_page(new_client, monkeypatch):
    from app import guard
    client = new_client()
    begin(client)
    monkeypatch.setattr(guard, "UPLOAD_BYTES", 10)
    host = str(client.base_url)
    page = client.post("/app/audits/1/1", data={"answer": "yes", "comment": "длинно"}, headers={"referer": host + "/app/audits/1/1"})
    assert page.status_code == 413 and 'href="/app/audits/1/1">Вернуться' in page.text
    page = client.post("/app/audits/1/1", data={"answer": "yes", "comment": "длинно"}, headers={"referer": "https://zlo.example/app"})
    assert "Вернуться<" not in page.text and "zlo" not in page.text


def test_used_words_leave_the_list(new_client, monkeypatch):
    client = new_client()
    register(client)
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "подмена")
    monkeypatch.setattr(drafter, "ask", lambda about, model=None: drafter.Draft("ok", {}, ["Во дворе живёт кот", "Есть подвал"], 0))
    client.post("/app/checklist/about", data={"about": "Во дворе живёт кот. Есть подвал."})
    client.post("/app/checklist/items/new", data={"question": "Кот не заходит в цех", "section": "Цех", "points": "10", "said": "Во дворе живёт кот"})
    page = client.get("/app/checklist").text
    assert "«Во дворе живёт кот»" not in page and "«Есть подвал»" in page
