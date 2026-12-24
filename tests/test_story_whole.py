"""Истории целиком: от регистрации до принятых исправлений, разными сетями и разным поведением."""
import pytest

from app import config, telegram
from helpers import audit, clock, fill, quick_disk, quick_passwords, start  # noqa: F401
from stories import no_background, add_point, invariants, login, network, point, screen, statuses, tasks  # noqa: F401
from test_flow import one, rows, write


def fix_all(owner, shift, audit_id, picture):
    for task in tasks(audit_id):
        assert shift.post(f"/my/tasks/{task['id']}", files=picture).status_code == 200
    for task in tasks(audit_id):
        owner.post(f"/app/tasks/{task['id']}/accept")


@pytest.mark.parametrize("size", [1, 3, 30])
def test_network_of_any_size_goes_the_whole_way(new_client, picture, size):
    names = [f"Пекарня номер {n}" for n in range(1, size + 1)]
    owner = network(new_client, *names)
    assert len(screen()) == size and {p["level"] for p in screen()} == {"none"}
    bad_ones = list(range(1, size + 1, 7))  # в большой сети нарушения не у всех
    for point_id in range(1, size + 1):
        audit(owner, no=(1,) if point_id in bad_ones else (), point=point_id, send=True)
    assert [p["id"] for p in screen()][:len(bad_ones)] == bad_ones  # с замечанием наверху
    for point_id in bad_ones:
        shift = login(new_client, one("SELECT login FROM point_list WHERE id=?", point_id)[0])
        audit_id = one("SELECT id FROM audits WHERE point_id=?", point_id)[0]
        fix_all(owner, shift, audit_id, picture)
    assert set(statuses()) == {"closed"} and {p["score"] for p in screen()} == {100}
    assert {p["level"] for p in screen()} == {"good"}
    page = owner.get("/app").text
    assert "Срочных проблем нет" in page and all(name in page for name in names)
    invariants()


def test_clean_check_makes_no_tasks_and_no_messages(new_client):
    owner = network(new_client, "Лесная")
    audit_id = audit(owner)
    page = owner.get(f"/app/audits/{audit_id}/result")
    assert "Замечаний нет" in page.text and "Отправить в пекарню" not in page.text
    owner.post(f"/app/audits/{audit_id}/send")
    assert not tasks() and not rows("SELECT * FROM notices")
    shift = login(new_client, "lesnaya")
    assert "Всё исправлено" in shift.get("/my").text
    assert shift.get(f"/my/audits/{audit_id}").status_code == 404  # пекарне тут нечего смотреть
    report = owner.get("/r/" + one("SELECT report_token FROM audits")[0]).text
    assert "Замечаний нет" in report and "Есть опасное нарушение" not in report
    assert screen()[0]["score"] == 100
    invariants()


def test_everything_is_wrong_and_still_fixable(new_client, picture):
    """Двадцать нарушений из двадцати: балл ноль, двадцать задач, пекарня закрывает все, балл сто."""
    owner = network(new_client, "Лесная")
    audit_id = audit(owner, no=range(1, 21), send=True)
    assert screen()[0]["score"] == 0 and screen()[0]["level"] == "bad" and len(tasks()) == 20
    shift = login(new_client, "lesnaya")
    assert "Замечаний: 20" in shift.get(f"/my/audits/{audit_id}").text
    fix_all(owner, shift, audit_id, picture)
    assert screen()[0]["score"] == 100 and screen()[0]["level"] == "good" and not screen()[0]["critical"]
    page = owner.get(f"/app/audits/{audit_id}/result").text
    assert "Всё исправлено" in page and "исправлений: 20" in page
    assert one("SELECT score FROM audits")[0] == 0  # в самой проверке остаётся то, что нашли
    invariants()


def test_returned_three_times_in_a_row(clock, new_client, picture):
    owner = network(new_client, "Лесная")
    audit_id = audit(owner, no=(6,), send=True)
    shift = login(new_client, "lesnaya")
    for round_ in (1, 2, 3):
        clock.set(2026, 12, 23 + round_, 9)
        shift.post("/my/tasks/1", files=picture)
        assert statuses() == ["review"]
        owner.post("/app/tasks/1/reopen", data={"comment": f"переделать, раз {round_}"})
        page = shift.get("/my/tasks/1").text
        assert f"раз {round_}" in page and (round_ == 1 or f"раз {round_ - 1}" not in page)
        assert tasks()[0]["due_at"] == f"2026-12-{max(26, 24 + round_)}T20:00"  # срок до 26-го ещё не вышел, раньше него не требуем
        assert "Вернули на доработку: 1" in shift.get("/my").text
        invariants()
    shift.post("/my/tasks/1", files=picture)
    owner.post("/app/tasks/1/accept")
    assert statuses() == ["closed"] and len(rows("SELECT * FROM photos WHERE task_id=1")) == 4
    assert screen()[0]["score"] == 100 and audit_id == 1
    invariants()


def test_silent_bakery_becomes_loud_after_the_deadline(clock, new_client, picture):
    owner = network(new_client, "Лесная", "Мира")
    audit(owner, no=(6,), send=True)  # обычное нарушение, три дня
    audit(owner, point=2)
    assert tasks()[0]["due_at"] == "2026-12-26T20:00"
    clock.set(2026, 12, 26, 17, 0)  # ровно 20:00 в Москве
    assert screen()[0]["overdue"] == 0 and "Просрочено задач" not in owner.get("/app").text
    clock.set(2026, 12, 26, 17, 1)
    first = screen()[0]
    assert (first["id"], first["overdue"], first["level"]) == (1, 1, "bad")
    assert "Просрочено задач: 1" in owner.get("/app").text and "Просрочена" in owner.get("/app/tasks/1").text
    shift = login(new_client, "lesnaya")
    assert "Срок прошёл" in shift.get("/my/tasks/1").text
    shift.post("/my/tasks/1", files=picture)  # опоздали, но сдать всё равно можно
    assert statuses() == ["review"] and screen()[0]["overdue"] == 0
    invariants()


def test_a_week_of_the_network_day_by_day(clock, new_client, picture):
    owner = network(new_client, "Лесная", "Мира", "Садовая")
    shifts = {1: "lesnaya", 2: "mira", 3: "sadovaya"}
    clock.set(2026, 12, 21, 7)
    audit(owner, no=(3, 6), send=True)  # понедельник: Лесная, опасное и обычное
    lesnaya = login(new_client, shifts[1])
    lesnaya.post(f"/my/tasks/{tasks(1)[0]['id']}", files=picture)
    assert screen()[0]["waiting"] == 1
    clock.set(2026, 12, 22, 7)
    owner.post(f"/app/tasks/{tasks(1)[0]['id']}/accept")  # вторник: приняли опасное, проверили Миру
    audit(owner, point=2, send=True)
    assert point(1)["critical"] is False and point(1)["score"] == 90
    clock.set(2026, 12, 23, 7)
    audit(owner, point=3, no=(11,), send=True)  # среда
    assert [p["id"] for p in screen()] == [1, 3, 2] or [p["id"] for p in screen()] == [1, 3, 2]
    clock.set(2026, 12, 25, 7)  # пятница: у Лесной вышел срок обычного замечания
    assert point(1)["overdue"] == 1 and point(3)["overdue"] == 0
    assert "Одна пекарня требует внимания" in owner.get("/app").text
    clock.set(2026, 12, 27, 7)  # воскресенье: вышел и у Садовой
    assert "Требуют внимания: 2" in owner.get("/app").text
    lesnaya.post(f"/my/tasks/{tasks(1)[1]['id']}", files=picture)
    owner.post(f"/app/tasks/{tasks(1)[1]['id']}/accept")
    sadovaya = login(new_client, shifts[3])
    fix_all(owner, sadovaya, 3, picture)
    assert set(statuses()) == {"closed"} and "Срочных проблем нет" in owner.get("/app").text
    clock.set(2026, 12, 28, 7)  # понедельник: по кругу, первой та, где не были дольше всех
    assert f'name="point_id" value="1"' in owner.get("/app").text
    order = owner.get("/app").text.split('id="which"')[1]
    assert order.index('value="1"') < order.index('value="2"') < order.index('value="3"')
    invariants()


def test_two_checks_of_one_bakery_in_a_row(clock, new_client, picture):
    """Вторая проверка не стирает долги первой, а на главной балл последней."""
    owner = network(new_client, "Лесная")
    audit(owner, no=(6,), send=True)
    clock.set(2026, 12, 23, 10)
    audit(owner, no=(6, 18), send=True)
    assert len(tasks()) == 3 and point()["open"] == 3
    assert point()["score"] == 80 and point()["delta"] == -10
    shift = login(new_client, "lesnaya")
    fix_all(owner, shift, 1, picture)
    assert point()["score"] == 80 and point()["open"] == 2  # исправления старой проверки новый балл не поднимают
    fix_all(owner, shift, 2, picture)
    assert point()["score"] == 100 and point()["was"] == 80 and point()["open"] == 0
    page = owner.get("/app/points/1").text
    assert "С исправлениями 100" in page and page.count('href="/r/') == 2
    invariants()


def test_checker_leaves_and_comes_back_two_days_later(clock, new_client, picture):
    owner = network(new_client, "Лесная")
    audit_id = start(owner)
    owner.post(f"/app/audits/{audit_id}/1", data={"answer": "yes"})
    owner.post(f"/app/audits/{audit_id}/2", data={"answer": "no", "comment": "пыль", "due_at": "2026-12-24T12:00"}, files=picture)
    clock.set(2026, 12, 25, 9)
    home = owner.get("/app").text
    assert "Продолжить: Лесная" in home and "отмечено 2 из 20" in home
    assert owner.get("/app/points/1").text.count("Продолжить проверку") == 1
    assert owner.post("/app/audits", data={"point_id": 1, "template_id": 1}).url.path == f"/app/audits/{audit_id}/3"
    fill_rest = [r["pos"] for r in rows("SELECT pos FROM audit_items WHERE answer IS NULL")]
    assert fill_rest[0] == 3 and len(fill_rest) == 18
    fill(audit_id, no=(2,))
    write("UPDATE audit_items SET comment='пыль', due_at='2026-12-24T12:00' WHERE pos=2")
    owner.post(f"/app/audits/{audit_id}/finish")
    [task] = tasks()
    assert task["details"] == "пыль" and task["due_at"] == "2026-12-28T20:00"  # выбранный срок уже прошёл, ставим новый
    assert one("SELECT COUNT(*) FROM audits")[0] == 1
    invariants()


def test_new_bakery_appears_in_the_middle_of_the_work(new_client, picture):
    owner = network(new_client, "Лесная")
    audit(owner, no=(6,), send=True)
    second = add_point(owner, "Мира")
    assert point(second)["level"] == "none" and "Ещё не проверяли" in owner.get("/app").text
    assert "Добавить" in owner.get("/app").text and "Мира, ещё не проверяли" not in owner.get("/app").text.split('id="which"')[0]
    shift = login(new_client, "mira")
    assert "Всё исправлено" in shift.get("/my").text and shift.get("/my/tasks/1").status_code == 404
    audit(owner, point=second, no=(17,), send=True)
    assert "Замечаний: 1" in shift.get("/my/audits/2").text and shift.get("/my/audits/1").status_code == 404
    invariants()


def test_ready_network_story(new_client, picture, monkeypatch):
    """Заполненная сеть для показа: в ней можно пройти весь путь и ничего не сломать."""
    monkeypatch.setattr(config, "READY_PASSWORD", "hleb-sol-7")
    owner = new_client()
    owner.post("/login", data={"email": "anna@pekarni.test", "password": "hleb-sol-7"})
    assert len(screen()) == 5
    invariants_before = len(tasks())
    shift = login(new_client, "lesnaya-4", "hleb-sol-7")
    for task in [t for t in tasks() if t["status"] == "open" and t["point_id"] == 1]:
        shift.post(f"/my/tasks/{task['id']}", files=picture)
        owner.post(f"/app/tasks/{task['id']}/accept")
    assert point(1)["open"] == 0 and point(1)["score"] == 100 and len(tasks()) == invariants_before
    owner.post("/app/points/1/password", data={"password": "drugoy-parol-9"})
    assert "пароль общий" in owner.get("/app/points/1").text or new_client().post(
        "/login", data={"email": "lesnaya-4", "password": "hleb-sol-7"}).url.path == "/my"
