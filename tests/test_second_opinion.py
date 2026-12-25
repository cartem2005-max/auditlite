"""Ошибки, которые 25.12 нашла другая нейросеть, когда сама прошла сервис. На старом коде каждая повторяется этими тестами."""
import json
from pathlib import Path

import pytest

from app import checklist, reader
from app.expiry import Label
from helpers import audit, clock, fill, image, main_screen, owner_of, quick_disk, quick_passwords, shift_of, start, upload  # noqa: F401
from test_ai_flow import at_date  # noqa: F401
from test_flow import one, rows
from test_reader import reading
from test_story_checklist import LIST, item_id


def answer(pos=4):
    return one("SELECT answer FROM audit_items WHERE pos=?", pos)[0]


# --- дата, которой нет на упаковке ---

@pytest.mark.parametrize("printed, day", [
    ("Годен до 26.01.2026", "2026-12-26"),  # 12 нашлось на стыке 01 и 2026
    ("годен до 21.12.26", "2026-11-21"),
    ("годен до 05.11.26", "2026-11-15"),
    ("изг 20.12.26 годен 25.12.26", "2026-12-26"),  # день из одной даты, месяц из другой
    ("годен до 26.12.25", "2026-12-25"),  # переставил день и год
    ("партия 2612 годен до 03.01.2027", "2026-12-26"),
    ("годен до 21.12.26", "2026-12"),  # потерял день: вышло бы до конца месяца
    ("годен до 22.12.25", "12-22"),  # потерял год
])
def test_date_is_checked_whole(printed, day):
    assert reader.to_result(reading(status="found", raw_text=printed, use_by_date=day)).status == "unreadable"


@pytest.mark.parametrize("printed, day", [
    ("Годен до 26.12.2026", "2026-12-26"), ("ГОДЕН ДО 5.1.27", "2027-01-05"), ("годен до 21/12/26", "2026-12-21"),
    ("годен до 21 12 26", "2026-12-21"), ("годен до 211226", "2026-12-21"), ("годен до 21122026", "2026-12-21"),
    ("годен до 21 декабря 2026 г.", "2026-12-21"), ("годен до 21ДЕК26", "2026-12-21"), ("EXP 05/2027", "2027-05"),
    ("годен до мая 2027", "2027-05"), ("BEST BEFORE 21 DEC 2026", "2026-12-21"), ("BEST BEFORE DEC 21 2026", "2026-12-21"),
    ("годен до 22.12", "12-22"), ("14:30 21.12.26 партия 7", "2026-12-21"), ("партия 12 годен до 03.01.27", "2027-01-03"),
    ("изг 20.12.26 годен 25.12.26", "2026-12-25"), ("2026-12-21", "2026-12-21"), ("годен до 29.02", "02-29"),
])
def test_usual_ways_to_print_a_date_still_pass(printed, day):
    assert reader.to_result(reading(status="found", raw_text=printed, use_by_date=day)).status == "found"


@pytest.mark.parametrize("fields, status", [
    (dict(raw_text="изг 20.12.26, 5 суток", shelf_life_value=5, shelf_life_unit="days"), "found"),
    (dict(raw_text="изг 20.12.26, 5 суток", shelf_life_value=15, shelf_life_unit="days"), "unreadable"),
    (dict(raw_text="изг 20.12.26, 5 суток", shelf_life_value=20, shelf_life_unit="days"), "unreadable"),  # 20 это число
    (dict(raw_text="изг 20.12.26, 72 часа", shelf_life_value=72, shelf_life_unit="days"), "unreadable"),
    (dict(raw_text="изг 20.12.26, 2 недели", shelf_life_value=14, shelf_life_unit="days"), "found"),
    (dict(raw_text="изг 20.12.26, 1 год", shelf_life_value=12, shelf_life_unit="months"), "found"),
    (dict(raw_text="изг 20.12.26 09:30, 24 ч", made_time="09:30", shelf_life_value=24, shelf_life_unit="hours"), "found"),
    (dict(raw_text="изг 20.12.26 09:30, 24 ч", made_time="19:30", shelf_life_value=24, shelf_life_unit="hours"), "unreadable"),
])
def test_shelf_life_and_time_are_checked_too(fields, status):
    assert reader.to_result(reading(status="found", made_date="2026-12-20", **fields)).status == status


def test_not_one_right_answer_is_lost():
    """57 сроков, которые Claude назвал на 60 фото. У двух последних срок посчитан от даты изготовления, в тексте его и не должно быть.
    У двух первых корейский порядок «год.месяц.день» и ни одной буквы рядом: у нас это прочли бы как день.месяц.год, пусть введёт человек."""
    saved = [json.loads(line) for line in Path("eval/expdate-60/rezultat-claude.jsonl").read_text("utf-8").splitlines()]
    lost = [r["foto"] for r in saved if r["srok"] and not {r["srok"], r["srok"][:7]} & reader.dates(r["tekst"])]
    assert lost == ["test_00182.jpg", "test_00183.jpg", "test_00289.jpg", "test_00437.jpg"]


# --- ответ ИИ без человека ---

@pytest.mark.parametrize("day, printed, press", [("2027-01-20", "20.01.27", "yes"), ("2026-12-20", "20.12.26", "no")])
def test_ai_answer_waits_for_a_person(at_date, day, printed, press):
    owner, read, _ = at_date
    fill(1)
    page = read(raw_text=printed, use_by_date=day)
    assert "Верно" in page.text and answer() is None
    assert "Не закончено: пункт 4" in owner.post("/app/audits/1/finish").text
    owner.post("/app/audits/1/4", data={"answer": press})
    assert answer() == press and owner.post("/app/audits/1/finish").url.path.endswith("/result")


def test_second_ai_reading_asks_again(at_date, picture):
    owner, read, _ = at_date
    read(raw_text="20.01.27", use_by_date="2027-01-20")
    owner.post("/app/audits/1/4", data={"answer": "yes"})
    owner.post("/app/audits/1/4/photo", files=picture)
    read(raw_text="21.01.27", use_by_date="2027-01-21")
    assert answer() is None
    owner.post("/app/audits/1/4/expiry/2/delete")
    assert answer() is None  # проще подтвердить ещё раз, чем угадать


# --- два продукта в одном пункте ---

@pytest.fixture
def milk_and_cream(new_client, clock):
    """Первым сняли свежее молоко, вторым просроченные сливки."""
    owner = owner_of(new_client)
    start(owner)
    for product, day in (("Молоко", "2027-01-10"), ("Сливки", "2026-12-20")):
        owner.post("/app/audits/1/4/photo", files=upload(image()))
        owner.post("/app/audits/1/4/expiry", data={"product": product, "use_by": day})
    fill(1, no=(4,))
    owner.post("/app/audits/1/finish")
    owner.post("/app/audits/1/send")
    return owner, shift_of(new_client)


def test_bakery_sees_the_expired_product(milk_and_cream):
    owner, shift = milk_and_cream
    fresh, expired = (r["filename"] for r in rows("SELECT p.filename FROM photos p JOIN expiry_reads r ON r.photo_id=p.id ORDER BY p.id"))
    pages = [shift.get("/my/tasks/1").text, owner.get("/app/tasks/1").text]
    shift.post("/my/tasks/1", files=upload(image()))
    pages.append(owner.get("/app/tasks/1").text)
    assert all(expired in page and fresh not in page for page in pages)


def test_same_request_twice_is_one_product(new_client, clock):
    owner = owner_of(new_client)
    start(owner)
    owner.post("/app/audits/1/4/photo", files=upload(image()))
    for _ in range(2):
        page = owner.post("/app/audits/1/4/expiry", data={"product": "Сливки", "use_by": "2026-12-20"})
    assert one("SELECT COUNT(*) FROM expiry_reads")[0] == 1 and "Просрочено на 3 дня" in page.text


# --- сводка и пустая проверка ---

def test_open_danger_is_not_hidden_by_the_next_check(new_client, picture):
    owner = owner_of(new_client)
    audit(owner, no=(3,), send=True)
    audit(owner, na=range(2, 21))
    assert (main_screen()["score"], main_screen()["level"]) == (100, "bad")
    assert "Срочных проблем нет" not in owner.get("/app").text
    shift_of(new_client).post("/my/tasks/1", files=picture)
    assert main_screen()["level"] == "bad"
    owner.post("/app/tasks/1/accept")
    assert main_screen()["level"] == "good" and "Срочных проблем нет" in owner.get("/app").text


def test_check_of_nothing_is_not_a_check(new_client):
    owner = owner_of(new_client)
    audit_id = start(owner)
    fill(audit_id, na=range(1, 21))
    page = owner.post(f"/app/audits/{audit_id}/finish")
    assert page.url.path.endswith("/finish") and "Отметьте хотя бы один пункт" in page.text
    assert one("SELECT finished_at FROM audits")[0] is None


# --- свой пункт ---

def test_rewritten_question_does_not_quote_the_law(new_client):
    owner = owner_of(new_client)
    old = one("SELECT id, question FROM template_items WHERE key<>'' AND pos=1")
    law = checklist.ITEMS[one("SELECT key FROM template_items WHERE id=?", old["id"])[0]].source
    assert law in owner.get(f"{LIST}/items/{old['id']}").text
    owner.post(f"{LIST}/items/{old['id']}", data={"question": "Кассир предлагает карту лояльности", "section": "Зал", "points": 3})
    new = item_id("Кассир предлагает карту лояльности", "draft")
    assert law not in owner.get(f"{LIST}/items/{new}").text and "Ваш пункт" in owner.get(LIST).text
    assert one("SELECT task_title FROM template_items WHERE id=?", new)[0] == "Не выполнено: кассир предлагает карту лояльности"


@pytest.mark.parametrize("question, title", [("Вывеска горит", "Не выполнено: вывеска горит"), ("QR-код на кассе", "Не выполнено: QR-код на кассе")])
def test_task_from_own_question_is_an_order(question, title):
    assert checklist.to_do(question) == title


# --- срок с часами ---

@pytest.mark.parametrize("clock_on_pack, state, shown", [("10:00", "expired", "23.12.2026, 10:00"), ("18:00", "today", "Годен сегодня до 18:00"),
                                                         ("", "today", "Годен до конца дня")])
def test_person_can_enter_the_hour(new_client, clock, clock_on_pack, state, shown):
    """Сейчас 23.12, 12:00. Без часов пирожное до десяти утра считалось бы свежим до ночи."""
    owner = owner_of(new_client)
    start(owner)
    owner.post("/app/audits/1/4/photo", files=upload(image()))
    page = owner.post("/app/audits/1/4/expiry", data={"product": "Эклер", "use_by": "2026-12-23", "use_by_time": clock_on_pack})
    assert one("SELECT state FROM expiry_reads")[0] == state and shown in page.text


def test_label_photo_is_shown_whole(new_client):
    owner = owner_of(new_client)
    start(owner)
    owner.post("/app/audits/1/4/photo", files=upload(image()))
    assert 'class="real whole"' in owner.get("/app/audits/1/4").text
    assert ".pic .whole{object-fit:contain}" in Path("app/static/style.css").read_text("utf-8")
