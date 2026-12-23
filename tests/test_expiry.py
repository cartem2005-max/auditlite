from datetime import datetime

import pytest

from app.expiry import ASK, EXPIRED, OK, SOON, TODAY, Label, judge

NOW = datetime(2026, 12, 23, 12, 0)


@pytest.mark.parametrize("use_by, state, text", [
    ("2026-12-21", EXPIRED, "Просрочено на 2 дня"),
    ("2026-12-22", EXPIRED, "Просрочено на 1 день"),
    ("2026-12-23", TODAY, "Годен до конца дня"),
    ("2026-12-24", SOON, "В сроке, остался 1 день"),
    ("2027-01-03", OK, "В сроке, осталось 11 дней"),
])
def test_use_by(use_by, state, text):
    verdict = judge(Label(use_by=use_by), NOW)
    assert (verdict.state, verdict.text) == (state, text)


def test_month_only_is_good_to_the_last_day():
    assert judge(Label(use_by="2026-12"), NOW).until.day == 31
    assert judge(Label(use_by="2026-11"), NOW).state == EXPIRED


def test_made_plus_life():
    assert judge(Label(made="2026-12-20", life=2, life_unit="days"), NOW).state == EXPIRED
    assert judge(Label(made="2026-12-20", life=3, life_unit="days"), NOW).state == TODAY
    assert judge(Label(made="2026-08-31", life=6, life_unit="months"), NOW).until.date().isoformat() == "2027-02-28"


def test_hours_need_the_time():
    assert judge(Label(made="2026-12-21", made_time="11:00", life=48, life_unit="hours"), NOW).text == "Срок вышел сегодня"
    assert judge(Label(made="2026-12-21", made_time="14:30", life=48, life_unit="hours"), NOW).text == "Годен сегодня до 14:30"
    assert judge(Label(made="2026-12-21", life=48, life_unit="hours"), NOW).state == ASK


@pytest.mark.parametrize("label", [
    Label(),
    Label(use_by="2026-02-31"),
    Label(use_by="2062-12-21"),
    Label(use_by="2016-12-21"),
    Label(made="2026-12-25", life=5, life_unit="days"),
    Label(made="2026-12-20"),
    Label(made="2026-12-20", life=5, life_unit="weeks"),
])
def test_strange_dates_go_to_a_person(label):
    assert judge(label, NOW).state == ASK
