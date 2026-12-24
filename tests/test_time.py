"""Время: полночь, смена года, 29 февраля, часы, часовые пояса пекарен."""
from datetime import date, datetime

import pytest

from app import config
from app.expiry import ASK, EXPIRED, OK, SOON, TODAY, Label, judge, with_year
from app.task_rules import due
from test_flow import one, write
from helpers import audit, clock, main_screen, owner_of, quick_disk, quick_passwords, start  # noqa: F401


@pytest.mark.parametrize("use_by, now, state", [
    ("2026-12-31", datetime(2026, 12, 31, 23, 59, 59), TODAY),
    ("2026-12-31", datetime(2027, 1, 1, 0, 0), EXPIRED),
    ("2027-01-01", datetime(2026, 12, 31, 23, 59), SOON),
    ("2028-02-29", datetime(2028, 2, 28, 23, 59), SOON),
    ("2028-02-29", datetime(2028, 3, 1, 0, 0), EXPIRED),
    ("2027-02-29", datetime(2027, 2, 27, 12, 0), ASK),
    ("2028-02", datetime(2028, 2, 29, 12, 0), TODAY),
    ("2027-02", datetime(2027, 3, 1, 0, 0), EXPIRED),
])
def test_edge_of_day_year_and_february(use_by, now, state):
    assert judge(Label(use_by=use_by), now).state == state


@pytest.mark.parametrize("made, life, unit, until", [
    ("2028-02-28", 1, "days", "2028-02-29"),
    ("2027-12-31", 1, "days", "2028-01-01"),
    ("2028-01-31", 1, "months", "2028-02-29"),
    ("2027-01-31", 1, "months", "2027-02-28"),
    ("2026-11-30", 3, "months", "2027-02-28"),
    ("2028-02-29", 12, "months", "2029-02-28"),
])
def test_life_counts_over_month_and_year(made, life, unit, until):
    now = datetime.fromisoformat(made + "T12:00")
    assert judge(Label(made=made, life=life, life_unit=unit), now).until.date().isoformat() == until


@pytest.mark.parametrize("now, state", [
    (datetime(2026, 12, 31, 23, 30), SOON),
    (datetime(2027, 1, 1, 0, 59), TODAY),
    (datetime(2027, 1, 1, 1, 0), TODAY),  # ровно в минуту окончания ещё можно
    (datetime(2027, 1, 1, 1, 0, 1), EXPIRED),
])
def test_hours_go_over_new_year(now, state):
    label = Label(made="2026-12-31", made_time="23:00", life=2, life_unit="hours")
    assert judge(label, now).state == state


@pytest.mark.parametrize("days, words", [(1, "остался 1 день"), (2, "осталось 2 дня"), (11, "осталось 11 дней"),
                                         (14, "осталось 14 дней"), (21, "остался 21 день"), (22, "осталось 22 дня"),
                                         (111, "осталось 111 дней")])
def test_days_are_spelled_right(days, words):
    use_by = date.fromordinal(date(2026, 12, 23).toordinal() + days).isoformat()
    assert judge(Label(use_by=use_by), datetime(2026, 12, 23, 12)).text == f"В сроке, {words}"


@pytest.mark.parametrize("life, unit", [(10 ** 9, "days"), (10 ** 9, "months"), (10 ** 12, "hours"), (0, "days"), (-3, "days")])
def test_nonsense_shelf_life_goes_to_a_person(life, unit):
    label = Label(made="2026-12-20", made_time="10:00", life=life, life_unit=unit)
    assert judge(label, datetime(2026, 12, 23)).state == ASK


@pytest.mark.parametrize("printed, today, full", [
    ("02-29", date(2028, 3, 1), "2028-02-29"),
    ("12-31", date(2027, 1, 1), "2026-12-31"),
    ("01-02", date(2026, 12, 30), "2027-01-02"),
])
def test_year_is_guessed_across_new_year(printed, today, full):
    assert with_year(printed, today) == full


def test_29_february_without_year_in_a_common_year_is_not_invented():
    assert judge(Label(use_by=with_year("02-29", date(2026, 3, 1))), datetime(2026, 3, 1)).state == ASK


@pytest.mark.parametrize("now, expired, critical, result", [
    (datetime(2026, 12, 23, 18, 59), True, True, datetime(2026, 12, 23, 20)),
    (datetime(2026, 12, 23, 19, 0), True, True, datetime(2026, 12, 23, 20)),
    (datetime(2026, 12, 31, 23, 30), True, True, datetime(2027, 1, 1, 0, 30)),
    (datetime(2026, 12, 31, 23, 30), False, True, datetime(2027, 1, 1, 20)),
    (datetime(2028, 2, 28, 10, 0), False, True, datetime(2028, 2, 29, 20)),
    (datetime(2028, 2, 28, 10, 0), False, False, datetime(2028, 3, 2, 20)),
])
def test_task_deadline_near_midnight_and_new_year(now, expired, critical, result):
    assert due(now, expired_product=expired, critical=critical) == result


@pytest.mark.parametrize("tz, verdict", [("Europe/Kaliningrad", "today"), ("Europe/Moscow", "today"),
                                         ("Asia/Yekaterinburg", "today"), ("Asia/Vladivostok", "expired")])
def test_each_bakery_lives_by_its_own_clock(new_client, clock, tz, verdict):
    """31 декабря 15:00 по Гринвичу: во Владивостоке уже 1 января."""
    client = owner_of(new_client)
    write("UPDATE points SET tz=?", tz)
    clock.set(2026, 12, 31, 15, 0)
    audit_id = start(client)
    client.post(f"/app/audits/{audit_id}/4/expiry", data={"use_by": "2026-12-31"})
    assert one("SELECT state FROM expiry_reads")[0] == verdict


@pytest.mark.parametrize("tz, deadline", [("Europe/Moscow", "2026-12-24T20:00"), ("Asia/Vladivostok", "2026-12-25T20:00")])
def test_task_deadline_is_in_bakery_time(new_client, clock, tz, deadline):
    client = owner_of(new_client)
    write("UPDATE points SET tz=?", tz)
    clock.set(2026, 12, 23, 18, 0)  # в Москве 21:00 23-го, во Владивостоке 04:00 24-го
    audit(client, no=(3,))
    assert one("SELECT due_at FROM tasks")[0] == deadline


@pytest.mark.parametrize("tz, overdue", [("Europe/Kaliningrad", 0), ("Asia/Vladivostok", 1)])
def test_overdue_is_in_bakery_time(new_client, clock, tz, overdue):
    client = owner_of(new_client)
    audit(client, no=(3,))
    write("UPDATE points SET tz=?", tz)
    write("UPDATE tasks SET due_at='2026-12-23T20:00'")
    clock.set(2026, 12, 23, 14, 0)  # в Калининграде 16:00, во Владивостоке полночь
    assert main_screen()["overdue"] == overdue


@pytest.mark.parametrize("tz, utc_hour, shown", [("Europe/Moscow", 22, "24.12.2026"), ("Asia/Vladivostok", 15, "24.12.2026")])
def test_report_shows_the_bakery_date(new_client, clock, tz, utc_hour, shown):
    client = owner_of(new_client)
    write("UPDATE points SET tz=?", tz)
    clock.set(2026, 12, 23, utc_hour, 30)
    audit(client)
    assert shown in client.get("/r/" + one("SELECT report_token FROM audits")[0]).text


def test_audit_ceiling_opens_again_next_day(new_client, clock, monkeypatch):
    monkeypatch.setattr(config, "AUDITS_PER_DAY", 2)
    client = owner_of(new_client)
    for _ in range(2):
        start(client)
        write("UPDATE audits SET finished_at=started_at")  # начатую сервис предложил бы продолжить
    assert "слишком много" in client.post("/app/audits", data={"point_id": 1, "template_id": 1}).text
    clock.set(2026, 12, 24, 9, 0)
    assert start(client) == 3


@pytest.mark.parametrize("due_at, words", [("2026-12-23T12:00", "срок уже прошёл"), ("завтра", "не похож на дату"),
                                           ("2026-02-30T10:00", "не похож на дату"), ("2027-12-24T20:00", "проверьте месяц и год")])
def test_bad_deadline_is_refused(new_client, clock, due_at, words):
    client = owner_of(new_client)
    audit_id = start(client)
    assert words in client.post(f"/app/audits/{audit_id}/1", data={"answer": "no", "due_at": due_at}).text
    assert tuple(one("SELECT answer, due_at FROM audit_items WHERE pos=1")) == ("no", None)


def test_far_but_real_date_is_not_accepted_silently():
    assert judge(Label(use_by="2040-01-01"), datetime(2026, 12, 23)).state == ASK
    assert judge(Label(use_by="2028-01-01"), datetime(2026, 12, 23)).state == OK
