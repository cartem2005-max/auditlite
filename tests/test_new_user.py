"""25.12 свежий проверяющий прошёл сервис с нуля. Здесь то, что он нашёл на экранах."""
import re

import pytest

from app import catalog, checklist, db
from helpers import audit, image, owner_of, quick_disk, quick_passwords, shift_of, upload  # noqa: F401
from test_flow import one


def few(client, point=1, no=()):
    """Проверили один пункт, на остальные ответили «Здесь этого нет»."""
    answers = [n for n in range(1, 21) if n not in no and n != 1]
    return audit(client, no=no, na=answers, point=point, send=bool(no))


# --- балл по одному пункту ---

def test_score_of_one_question_says_so_everywhere(new_client):
    owner = owner_of(new_client)
    audit(owner, no=(2,))
    few(owner)
    assert "проверили 1 из 20" in owner.get("/app").text and "к прошлой" not in owner.get("/app").text
    assert "Проверили 1 из 20" in owner.get("/app/points/1").text
    assert "Проверили 1 из 20 пунктов" in owner.get("/app/audits/2/result").text
    assert "Проверили 1 из 20 пунктов" in owner.get("/r/" + one("SELECT report_token FROM audits WHERE id=2")[0]).text


def test_next_full_audit_is_not_compared_with_one_question(new_client):
    owner = owner_of(new_client)
    few(owner)
    audit(owner, no=(2,))
    page = owner.get("/app").text
    assert "к прошлой" not in page and "проверили" not in page


@pytest.mark.parametrize("first, second, said", [((2,), (), "+3 к прошлой"), ((), (2,), "−3 к прошлой")])
def test_change_says_what_it_is_compared_with(new_client, first, second, said):
    owner = owner_of(new_client)
    audit(owner, no=first)
    audit(owner, no=second)
    assert said in owner.get("/app").text


def test_two_skipped_questions_are_normal(new_client):
    owner = owner_of(new_client)
    audit(owner, na=(1, 2))
    assert "проверили" not in owner.get("/app").text
    assert "Проверили 18 из 20 пунктов" in owner.get("/app/audits/1/result").text


# --- исправили и приняли ---

def test_report_calms_down_when_the_danger_is_fixed(new_client):
    owner = owner_of(new_client)
    audit(owner, no=(3,), send=True)  # третий вопрос опасный
    link = "/r/" + one("SELECT report_token FROM audits")[0]
    assert "Есть опасное нарушение" in owner.get(link).text
    shift_of(new_client).post("/my/tasks/1", files=upload(image()))
    assert "Есть опасное нарушение" in owner.get(link).text  # фото прислали, но ещё не приняли
    owner.post("/app/tasks/1/accept", data={"photo": one("SELECT MAX(id) FROM photos")[0]})
    page = owner.get(link).text
    assert "Опасное нарушение исправлено" in page and "Есть опасное нарушение" not in page


def test_second_photo_is_judged_against_the_request(new_client):
    owner = owner_of(new_client)
    audit(owner, no=(3,), send=True)
    shift = shift_of(new_client)
    shift.post("/my/tasks/1", files=upload(image()))
    owner.post("/app/tasks/1/reopen", data={"comment": "Салат ещё на витрине"})
    shift.post("/my/tasks/1", files=upload(image()))
    page = owner.get("/app/tasks/1").text
    assert "Вы просили: Салат ещё на витрине" in page
    assert page.count('<a class="shot" href="/photo/') == page.count('<img class="ph"')  # каждое фото можно открыть крупно


# --- вопросы, где «Да» значило «всё плохо» ---

def test_yes_is_always_good():
    assert not [i.question for i in catalog.ITEMS.values() if re.search(r"\b(нет|отсутству\w+)\b", i.question, re.I)]


def test_old_lists_get_new_words_and_keep_the_source(new_client):
    owner_of(new_client)
    con = db.connect()
    for old, new in catalog.RENAMED.items():
        assert con.execute("UPDATE template_items SET question=? WHERE question=?", (old, new)).rowcount == 1
    con.commit()
    db.init()
    texts = {r["question"] for r in con.execute("SELECT question FROM template_items")}
    con.close()
    assert not texts & set(catalog.RENAMED) and set(catalog.RENAMED.values()) <= texts
    for old, new in catalog.RENAMED.items():
        item = next(i for i in catalog.ITEMS.values() if i.question == new)
        assert checklist.origin({"key": item.key, "question": old}) is item  # в прошлых проверках остались старые слова
