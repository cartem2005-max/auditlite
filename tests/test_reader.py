"""ИИ заменён заглушкой: проверяем, что делает сервис с любым его ответом."""
from datetime import date, timedelta

import pytest

from app import config, reader
from app.expiry import Label, with_year
from test_flow import one, register, today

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
    day = today() - timedelta(days=2)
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
    client.post("/app/audits/1/4/photo/1/delete")  # «Снять заново»
    assert "слишком далеко" in shoot(reader.Result("found", Label(use_by="2001-01-01"), "", "01.01.01"))
    assert "В сроке" in client.post("/app/audits/1/4/expiry", data={"use_by": (today() + timedelta(days=9)).isoformat()}).text


def test_daily_limit_stops_calls(at_expiry, monkeypatch):
    _, shoot, calls = at_expiry
    monkeypatch.setattr(config, "AI_COMPANY_LIMIT", 1)
    shoot(reader.Result("failed"))
    assert "На сегодня чтения закончились" in shoot(reader.Result("failed")) and len(calls) == 1


@pytest.mark.parametrize("printed, today, full", [("12-23", date(2026, 12, 23), "2026-12-23"), ("01-01", date(2026, 12, 31), "2027-01-01"),
                                                  ("12-31", date(2027, 1, 2), "2026-12-31"), ("13-40", date(2026, 12, 23), "13-40"),
                                                  ("2026-12", date(2026, 12, 23), "2026-12"), (None, date(2026, 12, 23), None)])
def test_missing_year_is_the_nearest_one(printed, today, full):
    assert with_year(printed, today) == full


def test_short_life_label_without_year():
    day = today()
    got = reader.to_result(reading(status="found", raw_text=f"Изготовлено {day:%d.%m} 09:30 Срок годности 24 часа", made_date=f"{day:%m-%d}",
                                   made_time="09:30", shelf_life_value=24, shelf_life_unit="hours"))
    assert got.label.made == day.isoformat() and got.label.life == 24


RICE = "AB CHIQARILGAN SANA / ИЗГОТОВЛЕНИЯ OLANGAN SANA / ДАТА ФАСОВКИ 13.03.2026"  # пачка риса из замера, срок на другой стороне


@pytest.mark.parametrize("fields", [dict(status="unreadable"), dict(status="found", made_date="2026-03-13"), dict(status="ambiguous", made_date="2026-03-13")])
def test_packing_date_is_named_and_not_called_unreadable(fields):
    got = reader.to_result(reading(raw_text=RICE, product="Рис", **fields))
    assert got.status == "made" and got.label is None and got.product == "Рис"
    assert "дата фасовки 13.03.2026" in got.why and "разобрать" not in got.why


@pytest.mark.parametrize("raw", ["ИЗГОТОВЛЕНО 13.03.2026 ГОДЕН ДО 1?.09.2026", "Дата изготовления 13.03.2026, срок годности на крышке", "13.03.2026",
                                 "Изготовлено 13.03.2026, 180 суток", "Изготовлено 13.03.2026 20.03.2026", "Дата изготовления"])
def test_other_dates_keep_the_old_words(raw):
    assert reader.to_result(reading(status="unreadable", raw_text=raw)).status == "unreadable"


def test_packing_date_on_the_screen(at_expiry):
    _, shoot, _ = at_expiry
    page = shoot(reader.to_result(reading(status="unreadable", raw_text=RICE)))
    assert "Это не срок годности" in page and "дата фасовки 13.03.2026" in page and "Снять заново" in page
