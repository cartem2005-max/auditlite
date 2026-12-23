"""ИИ заменён заглушкой: проверяем, что делает сервис с любым его ответом."""
from datetime import date, timedelta

import pytest

from app import bakery, config, main, reader
from app.expiry import Label, with_year
from app.pictures import picture as picture_name
from test_flow import one, register

EMPTY = dict(product=None, use_by_date=None, use_by_time=None, made_date=None, made_time=None,
             shelf_life_value=None, shelf_life_unit=None)


def reading(**fields):
    return reader.Reading(**{**EMPTY, **fields})


def test_reads_what_is_printed():
    got = reader.to_result(reading(status="found", raw_text="ГОДЕН ДО 21.12.26", use_by_date="2026-12-21", product="Сливки"))
    assert got.status == "found" and got.label == Label(use_by="2026-12-21") and got.product == "Сливки"


@pytest.mark.parametrize("raw, day", [("ГОДЕН ДО 2?.12.26", "2026-12-28"), ("партия 0412", "2026-12-21"), ("", "2026-12-21"),
                                      ("ГОДЕН ДО 21.12.26", "мусор")])
def test_invented_date_is_dropped(raw, day):
    got = reader.to_result(reading(status="found", raw_text=raw, use_by_date=day))
    assert got.label is None and got.status == "unreadable"


@pytest.mark.parametrize("status", ["unreadable", "no_date", "handwritten", "ambiguous"])
def test_doubt_goes_to_a_person(status):
    got = reader.to_result(reading(status=status, raw_text="21.12.26", use_by_date="2026-12-21"))
    assert got.label is None and "сами" in got.why


@pytest.fixture
def at_expiry(new_client, picture, monkeypatch):
    """Проверка открыта на пункте со сроком, фото снято, ИИ отвечает тем, что задано."""
    client, calls = new_client(), []
    register(client)
    client.post("/app/audits", data={"point_id": 1, "template_id": 1})
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "test")

    def shoot(result):
        monkeypatch.setattr(reader, "read", lambda jpeg: calls.append(jpeg) or result)
        client.post("/app/audits/1/4/photo", files=picture)
        return client.post("/app/audits/1/4/read").text

    return client, shoot, calls


def test_expired_product_from_photo(at_expiry):
    client, shoot, calls = at_expiry
    day = date.today() - timedelta(days=2)
    page = shoot(reader.Result("found", Label(use_by=day.isoformat()), "Сливки 33 %", "ГОДЕН ДО", 100, 20, 900))
    assert "Просрочено на 2 дня" in page and "На упаковке: ГОДЕН ДО" in page and "Верно, есть просрочка" in page
    assert tuple(one("SELECT source, state FROM expiry_reads")) == ("ai", "expired")
    client.post("/app/audits/1/4/read")
    assert len(calls) == 1  # одно фото читается один раз
    page = client.post("/app/audits/1/4/expiry/1/delete").text
    assert "Введите дату" in page and 'value="Сливки 33 %"' in page


def test_failure_leaves_manual_input(at_expiry):
    client, shoot, _ = at_expiry
    page = shoot(reader.Result("failed"))
    assert "Не получилось прочитать" in page and 'type="date"' in page
    assert "слишком далеко" in shoot(reader.Result("found", Label(use_by="2001-01-01"), "", "01.01.01"))
    assert "В сроке" in client.post("/app/audits/1/4/expiry", data={"use_by": (date.today() + timedelta(days=9)).isoformat()}).text


def test_daily_limit_stops_calls(at_expiry, monkeypatch):
    _, shoot, calls = at_expiry
    monkeypatch.setattr(config, "AI_COMPANY_LIMIT", 1)
    shoot(reader.Result("failed"))
    assert "На сегодня чтения закончились" in shoot(reader.Result("failed")) and len(calls) == 1


def test_example_photo_only_in_demo(new_client):
    guest, owner = new_client(), new_client()
    guest.post("/demo")
    audit = guest.post("/app/audits", data={"point_id": 1, "template_id": 1}).url.path.rsplit("/", 1)[0]
    assert "какая дата" in guest.post(audit + "/4/photo", data={"example": "1"}).text.lower()
    assert guest.post(audit + "/4/photo/1/delete").status_code == 200 and one("SELECT COUNT(*) FROM photos")[0] == 0
    register(owner)
    own = owner.post("/app/audits", data={"point_id": 6, "template_id": 2}).url.path.rsplit("/", 1)[0]
    assert owner.post(own + "/4/photo", data={"example": "1"}).status_code == 404


def test_every_demo_question_has_both_examples():
    folder = main.HERE / "static" / "samples"
    for question in (row["question"] for row in bakery.CHECKLIST):
        name = picture_name(question, "plain")
        assert (folder / f"{name}.jpg").exists() and (folder / f"{name}-done.jpg").exists(), question


@pytest.mark.parametrize("printed, today, full", [("12-23", date(2026, 12, 23), "2026-12-23"), ("01-01", date(2026, 12, 31), "2027-01-01"),
                                                  ("12-31", date(2027, 1, 2), "2026-12-31"), ("13-40", date(2026, 12, 23), "13-40"),
                                                  ("2026-12", date(2026, 12, 23), "2026-12"), (None, date(2026, 12, 23), None)])
def test_missing_year_is_the_nearest_one(printed, today, full):
    assert with_year(printed, today) == full


def test_short_life_label_without_year():
    day = date.today()
    got = reader.to_result(reading(status="found", raw_text=f"Изготовлено {day:%d.%m} 09:30 Срок годности 24 часа", made_date=f"{day:%m-%d}",
                                   made_time="09:30", shelf_life_value=24, shelf_life_unit="hours"))
    assert got.label.made == day.isoformat() and got.label.life == 24
