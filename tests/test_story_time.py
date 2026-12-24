"""Сроки во времени: пояса, полночь, выходные, конец года, просрочка появляется и исчезает."""
import pytest

from helpers import audit, clock, quick_disk, quick_passwords, start, fill  # noqa: F401
from stories import no_background, add_point, invariants, login, network, point, tasks  # noqa: F401
from test_flow import one, rows, write


@pytest.mark.parametrize("utc, critical_due, usual_due", [
    ((2026, 12, 23, 9, 0), "2026-12-24T20:00", "2026-12-26T20:00"),
    ((2026, 12, 23, 21, 0), "2026-12-25T20:00", "2026-12-27T20:00"),  # уже полночь
    ((2026, 12, 25, 9, 0), "2026-12-26T20:00", "2026-12-28T20:00"),  # пятница: выходные считаются как все дни
    ((2026, 12, 31, 9, 0), "2027-01-01T20:00", "2027-01-03T20:00"),
    ((2028, 2, 28, 9, 0), "2028-02-29T20:00", "2028-03-02T20:00"),
])
def test_deadlines_on_the_calendar(clock, new_client, utc, critical_due, usual_due):
    owner = network(new_client, "Лесная")
    clock.set(*utc)
    audit(owner, no=(3, 6))
    assert sorted(t["due_at"] for t in tasks()) == [critical_due, usual_due]


@pytest.mark.parametrize("tz, due", [("Europe/Kaliningrad", "2026-12-26T20:00"), ("Asia/Vladivostok", "2026-12-27T20:00")])
def test_each_bakery_counts_days_by_its_own_date(clock, new_client, tz, due):
    owner = network(new_client)
    add_point(owner, "Дальняя", tz=tz)
    clock.set(2026, 12, 23, 15, 0)  # во Владивостоке уже 24-е
    audit(owner, no=(6,))
    assert tasks()[0]["due_at"] == due


def test_same_moment_late_in_the_east_not_in_the_west(clock, new_client):
    owner = network(new_client)
    add_point(owner, "Восток", tz="Asia/Vladivostok")
    add_point(owner, "Запад", tz="Europe/Kaliningrad")
    for n in (1, 2):
        audit(owner, no=(6,), point=n, send=True)
    write("UPDATE tasks SET due_at='2026-12-24T20:00'")
    clock.set(2026, 12, 24, 12, 0)  # 22:00 на востоке, 14:00 на западе
    assert point(1)["overdue"] == 1 and point(2)["overdue"] == 0
    assert "Просрочена" in owner.get("/app/tasks/1").text and "Просрочена" not in owner.get("/app/tasks/2").text
    assert "Срок прошёл" in login(new_client, "vostok").get("/my/tasks/1").text
    assert "Срок прошёл" not in login(new_client, "zapad").get("/my/tasks/2").text


def test_overdue_appears_disappears_and_comes_back(clock, new_client, picture):
    owner = network(new_client, "Лесная")
    audit(owner, no=(6,), send=True)
    shift = login(new_client, "lesnaya")
    clock.set(2026, 12, 27, 9)
    assert point()["overdue"] == 1
    shift.post("/my/tasks/1", files=picture)
    assert point()["overdue"] == 0 and point()["level"] == "good"
    owner.post("/app/tasks/1/reopen", data={"comment": "ещё раз"})
    assert point()["overdue"] == 0 and tasks()[0]["due_at"] == "2026-12-28T20:00"  # вернули: срок заново
    clock.set(2026, 12, 28, 17, 1)
    assert point()["overdue"] == 1 and point()["level"] == "bad"
    shift.post("/my/tasks/1", files=picture)
    owner.post("/app/tasks/1/accept")
    clock.set(2027, 3, 1, 9)
    assert point()["overdue"] == 0 and "Просроч" not in owner.get("/app").text
    invariants()


@pytest.mark.parametrize("chosen", ["2026-12-23T12:01", "2027-01-15T08:00"])  # через минуту и через три недели
def test_checker_chooses_the_deadline(clock, new_client, chosen):
    owner = network(new_client, "Лесная")
    audit_id = start(owner)
    owner.post(f"/app/audits/{audit_id}/6", data={"answer": "no", "due_at": chosen})
    fill(audit_id, no=(6,))
    owner.post(f"/app/audits/{audit_id}/finish")
    assert tasks()[0]["due_at"] == chosen


@pytest.mark.parametrize("chosen, words", [("2026-12-23T12:00", "уже прошёл"),
                                           ("завтра", "не похож на дату")])
def test_bad_chosen_deadline_keeps_the_rest(clock, new_client, chosen, words):
    """Срок просим заново, а отметку и комментарий набирать второй раз не заставляем."""
    owner = network(new_client, "Лесная")
    audit_id = start(owner)
    page = owner.post(f"/app/audits/{audit_id}/6", data={"answer": "no", "comment": "x", "due_at": chosen})
    assert words in page.text
    assert one("SELECT answer, comment, due_at FROM audit_items WHERE pos=6")[:] == ("no", "x", None)


def test_sent_after_new_year(clock, new_client):
    """Проверили 30 декабря, а отправить забыли до 5 января: пекарня получает живые сроки."""
    owner = network(new_client, "Лесная")
    clock.set(2026, 12, 30, 9)
    audit(owner, no=(3, 6))
    clock.set(2027, 1, 5, 9)
    owner.post("/app/audits/1/send")
    assert sorted(t["due_at"] for t in tasks()) == ["2027-01-06T20:00", "2027-01-08T20:00"]
    assert point()["overdue"] == 0


def test_report_date_does_not_drift(clock, new_client):
    owner = network(new_client, "Лесная")
    clock.set(2026, 12, 31, 22, 30)  # в Москве уже 2027
    audit(owner, no=(6,))
    assert "01.01.2027" in owner.get("/app/points/1").text
    assert "01.01.2027" in owner.get("/r/" + one("SELECT report_token FROM audits")[0]).text


def test_expired_product_found_late_in_the_evening(clock, new_client, picture):
    """Молоко просрочено, на часах 23:30: убрать за час, то есть уже завтрашним числом."""
    owner = network(new_client, "Лесная")
    clock.set(2026, 12, 23, 20, 30)
    audit_id = start(owner)
    fill(audit_id, no=(7,))
    owner.post(f"/app/audits/{audit_id}/7/expiry", data={"product": "Молоко", "use_by": "2026-12-22"})
    owner.post(f"/app/audits/{audit_id}/finish")
    assert tasks()[0]["due_at"] == "2026-12-24T00:30"
    assert "Молоко: просрочено на 1 день" in tasks()[0]["details"]


def test_product_ages_while_the_checker_is_away(clock, new_client, picture):
    owner = network(new_client, "Лесная")
    audit_id = start(owner)
    owner.post(f"/app/audits/{audit_id}/7/photo", files=picture)
    owner.post(f"/app/audits/{audit_id}/7/expiry", data={"product": "Молоко", "use_by": "2026-12-24"})
    fill(audit_id)
    write("UPDATE audit_items SET answer='yes' WHERE pos=7")
    clock.set(2026, 12, 26, 9)
    owner.post(f"/app/audits/{audit_id}/finish")
    assert [(t["details"], t["due_at"]) for t in tasks()] == [("Молоко: просрочено на 2 дня", "2026-12-26T20:00")]
    assert one("SELECT score, critical_failed FROM audits")[:] == (75, 1)
    invariants()
