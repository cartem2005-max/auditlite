"""ИИ молчит, опаздывает или несёт не то: человек всё равно доходит до конца руками. Настоящего ИИ здесь нет."""
import anthropic
import httpx2 as httpx
import pytest

from app import config, drafter, reader
from helpers import clock, fill, quick_disk, quick_passwords, start  # noqa: F401
from stories import no_background, invariants, network, tasks  # noqa: F401
from test_ai_flow import ASKED, answered, fake_claude, reply
from test_flow import one, rows, write
from test_reader import reading

LIST = "/app/checklist"
STORY = "Печём сами, стоит кофемашина, есть столики."


@pytest.fixture
def keyed(monkeypatch):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "подмена")


@pytest.fixture
def check(new_client, picture, keyed, clock):
    """Проверка дошла до молока, фото упаковки снято."""
    owner = network(new_client, "Лесная")
    audit_id = start(owner)
    here = f"/app/audits/{audit_id}/7"
    owner.post(here + "/photo", files=picture)
    return owner, audit_id, here


def by_hand_to_the_end(owner, audit_id, here, use_by="2026-12-20"):
    page = owner.get(here)
    assert page.status_code == 200 and 'name="use_by"' in page.text
    owner.post(here + "/expiry", data={"product": "Молоко", "use_by": use_by})
    fill(audit_id)
    write("UPDATE audit_items SET answer='no' WHERE pos=7")
    assert owner.post(f"/app/audits/{audit_id}/finish").url.path.endswith("/result")
    assert [t["title"] for t in tasks()] and "Молоко" in tasks()[0]["details"]
    invariants()


@pytest.mark.parametrize("outcome", [
    answered(529), anthropic.APITimeoutError(request=ASKED), reply("refusal"), reply("max_tokens"),
    reply(parsed=reading(status="handwritten", use_by_date=None, raw_text="от руки")),
    reply(parsed=reading(status="found", use_by_date="2031-07-07", raw_text="свежее молоко")),  # даты в тексте нет: выдумана
    reply(parsed=reading(status="found", use_by_date="2026-13-45", raw_text="45.13.2026")),
    reply(parsed=reading(status="found", use_by_date="1999-01-01", raw_text="годен до 01.01.1999")),
    reply(parsed=reading(status="found", use_by_date=None, made_date="2027-05-05", raw_text="изг 05.05.2027", shelf_life_value=5, shelf_life_unit="days")),
], ids=["529", "таймаут", "отказ", "обрезан", "от руки", "выдумал дату", "такой даты нет", "древняя", "из будущего"])
def test_bad_reading_ends_with_hands(monkeypatch, check, outcome):
    owner, audit_id, here = check
    fake_claude(monkeypatch, outcome)
    assert owner.post(here + "/read").status_code == 200
    assert not rows("SELECT * FROM expiry_reads") and one("SELECT answer FROM audit_items WHERE pos=7")[0] is None
    assert one("SELECT status FROM ai_reads")[0] != "started"
    by_hand_to_the_end(owner, audit_id, here)


def test_ai_layer_crashes_in_an_unknown_way(monkeypatch, check):
    """Даже ошибка, которую никто не ждал, не запирает пункт."""
    owner, audit_id, here = check
    fake_claude(monkeypatch, RuntimeError("внезапно"))
    with pytest.raises(RuntimeError):  # на живом сервисе это страница «Не получилось»
        owner.post(here + "/read")
    by_hand_to_the_end(owner, audit_id, here)


def test_ai_reads_wrong_and_person_corrects(monkeypatch, check):
    owner, audit_id, here = check
    fake_claude(monkeypatch, reply(parsed=reading(status="found", use_by_date="2026-12-02", raw_text="годен до 02.12.2026", product="Сливки")))
    owner.post(here + "/read")
    assert one("SELECT answer FROM audit_items WHERE pos=7")[0] is None and "Просрочено" in owner.get(here).text
    assert "просрочка" in owner.post(here, data={"answer": "yes"}).text  # просто так «Да» не поставить
    owner.post(f"{here}/expiry/1/delete")
    owner.post(here + "/expiry", data={"product": "Сливки", "use_by": "2027-01-02"})
    assert one("SELECT answer FROM audit_items WHERE pos=7")[0] == "yes"
    fill(audit_id)
    owner.post(f"/app/audits/{audit_id}/finish")
    assert not tasks()
    invariants()


@pytest.mark.parametrize("meanwhile", ["ввёл сам", "удалил фото", "удалил проверку", "завершил проверку"])
def test_ai_answers_too_late(monkeypatch, check, meanwhile):
    """Пока ИИ думал, человек ушёл дальше: поздний ответ ничего не переписывает."""
    owner, audit_id, here = check

    def slow(jpeg, model=None):
        if meanwhile == "ввёл сам":
            owner.post(here + "/expiry", data={"product": "Молоко", "use_by": "2027-01-02"})
        elif meanwhile == "удалил фото":
            owner.post(f"{here}/photo/1/delete")
        elif meanwhile == "удалил проверку":
            owner.post(f"/app/audits/{audit_id}/delete")
        else:
            owner.post(here + "/expiry", data={"product": "Молоко", "use_by": "2027-01-02"})
            fill(audit_id)
            owner.post(f"/app/audits/{audit_id}/finish")
        return reader.to_result(reading(status="found", use_by_date="2026-12-02", raw_text="годен до 02.12.2026"))

    monkeypatch.setattr(reader, "read", slow)
    assert owner.post(here + "/read").status_code == (404 if meanwhile == "удалил проверку" else 200)
    assert not rows("SELECT * FROM expiry_reads WHERE state='expired'") and not tasks()
    invariants()


def test_reading_limit_used_up(monkeypatch, check):
    owner, audit_id, here = check
    monkeypatch.setattr(config, "AI_COMPANY_LIMIT", 0)
    monkeypatch.setattr(reader, "read", lambda *a: pytest.fail("лимит не остановил ИИ"))
    owner.post(here + "/read")
    assert "закончились" in owner.get(here).text
    by_hand_to_the_end(owner, audit_id, here)


def test_key_disappears_between_photo_and_press(monkeypatch, check):
    owner, audit_id, here = check
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "")
    owner.post(here + "/read")
    by_hand_to_the_end(owner, audit_id, here)


def fake_drafter(monkeypatch, outcome):
    class Fake:
        def __init__(self, **_):
            self.messages = self

        def parse(self, **_):
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

    monkeypatch.setattr(drafter.anthropic, "Anthropic", Fake)


def unreadable_answer():
    """Сервер ответил 200, но не тем, что обещал: у SDK для этого своя ошибка."""
    return anthropic.APIResponseValidationError(httpx.Response(200, request=ASKED), None)


@pytest.mark.parametrize("outcome", [
    answered(429), answered(500), anthropic.APIConnectionError(request=ASKED),
    ValueError("кривой"), reply("refusal"), reply(), unreadable_answer(),
], ids=["429", "500", "нет связи", "кривой", "отказ", "пусто", "ответ не по форме"])
def test_story_survives_any_ai_trouble(monkeypatch, new_client, keyed, outcome):
    owner = network(new_client, "Лесная")
    fake_drafter(monkeypatch, outcome)
    page = owner.post(LIST + "/about", data={"about": STORY})
    assert page.status_code == 200 and "Отметьте сами" in page.text, "владелец увидел ошибку сервиса вместо подсказки"
    owner.post(LIST + "/features/coffee", data={"has": "1"})
    owner.post(LIST + "/save")
    assert "Пунктов: 21" in owner.get("/app").text


def test_owner_skips_the_story_and_works_at_once(new_client):
    owner = network(new_client, "Лесная")
    assert "Отметьте сами" in owner.post(LIST + "/about", data={"about": STORY}).text
    assert start(owner) == 1 and one("SELECT COUNT(*) FROM audit_items")[0] == 20
