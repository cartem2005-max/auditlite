"""Чек-лист под свою пекарню: рассказ, черновик от ИИ, правка человеком, сохранение. ИИ здесь подменён, в сеть тесты не ходят."""
import sqlite3

import pytest

from app import catalog, checklist, config, db, drafter
from app.drafter import Answer, Draft, Found
from tests.test_flow import enter, one, register, rows

LIST = "/app/checklist"
STORY = "Печём сами, стоит кофемашина, есть столики. Салаты не делаем, супов нет. Во дворе живёт кот."


def questions(status):
    return [r["question"] for r in rows("SELECT i.question FROM template_items i JOIN templates t ON t.id=i.template_id WHERE t.status=? ORDER BY i.pos", status)]


@pytest.fixture
def owner(new_client, monkeypatch):
    client = new_client()
    register(client)
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "подмена")
    return client


@pytest.fixture
def ai(monkeypatch):
    """Отвечает так, как ответил бы ИИ, но настоящую проверку ответа проходит."""
    calls = []
    answer = Answer(found=[Found(feature="coffee", has=True, quote="стоит кофемашина"), Found(feature="seats", has=True, quote="есть столики"),
                           Found(feature="salads", has=False, quote="Салаты не делаем"), Found(feature="hot", has=False, quote="супов нет"),
                           Found(feature="fryer", has=True, quote="жарим пончики")], missing=["Во дворе живёт кот", "Есть подвал"])

    def ask(about, model=None):
        calls.append(about)
        return Draft("ok", *drafter.check(answer, about), tokens_in=100, tokens_out=50, ms=5)

    monkeypatch.setattr(drafter, "ask", ask)
    return calls


# --- база ---

def test_every_question_has_a_source():
    assert len(catalog.BASE) == 20 and len(catalog.ITEMS) == 20 + sum(len(f.items) for f in catalog.FEATURES)
    assert len({i.question for i in catalog.ITEMS.values()}) == len(catalog.ITEMS)
    for item in catalog.ITEMS.values():
        assert item.section in catalog.SECTIONS and item.points in (3, 10, 25) and len(item.question) <= 60
        assert item.source == catalog.HABIT and not item.law or ", п. " in item.source and len(item.law) > 20
        assert set(item.needs) <= set(catalog.BY_KEY)


# --- что код принимает от ИИ ---

@pytest.mark.parametrize("feature, has, quote, taken", [
    ("coffee", True, "стоит кофемашина", True),
    ("coffee", True, "Стоит  КОФЕМАШИНА.", True),  # регистр, пробелы и точка не важны
    ("coffee", True, "есть кофе-аппарат", False),  # таких слов в рассказе нет
    ("coffee", True, "", False),
    ("coffee", True, "кофе", False),  # кусок слова это не слова владельца
    ("salads", True, "Салаты не делаем", False),  # сказано «не», а ИИ понял наоборот
    ("salads", False, "Салаты не делаем", True),
    ("coffee", False, "стоит кофемашина", False),
])
def test_code_checks_every_answer(feature, has, quote, taken):
    features, _, dropped = drafter.check(Answer(found=[Found(feature=feature, has=has, quote=quote)], missing=[]), STORY)
    assert (feature in features) is taken and dropped == (not taken)


def test_yes_and_no_about_one_thing_is_not_an_answer():
    story = "На Мира есть столики. На Лесной столиков нет."
    found = [Found(feature="seats", has=True, quote="есть столики"), Found(feature="seats", has=False, quote="столиков нет")]
    assert drafter.check(Answer(found=found, missing=[]), story)[0] == {}


# --- черновик ---

def test_story_becomes_a_draft_and_checks_do_not_change(owner, ai):
    page = owner.post(LIST + "/about", data={"about": STORY})
    assert page.url.path == LIST and "Черновик готов" in page.text
    assert "«стоит кофемашина»" in page.text and "Вы написали: «Салаты не делаем», «супов нет»" in page.text
    draft = questions("draft")
    assert set(draft) - set(questions("ready")) == {"Кофемашину помыли по инструкции", "Столики протирают после каждого гостя", "Посуда и приборы чистые и сухие"}
    assert not any("масло" in q.lower() for q in draft)  # фритюр ИИ выдумал, код его не пустил
    assert "«Во дворе живёт кот»" in page.text and "подвал" not in page.text
    assert "Салаты и горячее приготовлены сегодня" in draft  # сомнительное сам не убирает
    assert len(questions("ready")) == 20
    owner.post("/app/audits", data={"point_id": 1, "template_id": 1})
    assert one("SELECT COUNT(*) FROM audit_items")[0] == 20  # проверка идёт по сохранённому


def test_same_story_gives_the_same_list_and_is_paid_once(owner, ai):
    owner.post(LIST + "/about", data={"about": STORY})
    first = questions("draft")
    owner.post(LIST + "/discard")
    assert questions("draft") == []
    owner.post(LIST + "/about", data={"about": STORY})
    assert questions("draft") == first and len(ai) == 1
    assert tuple(one("SELECT status, tokens_in, tokens_out, dropped FROM ai_drafts")) == ("ok", 100, 50, 2)


def test_save_keeps_the_list_number(owner, ai):
    owner.post(LIST + "/about", data={"about": STORY})
    draft = questions("draft")
    assert owner.post(LIST + "/save").url.path == "/app"
    owner.post(LIST + "/save")  # второе нажатие
    assert questions("ready") == draft and questions("draft") == []
    owner.post("/app/audits", data={"point_id": 1, "template_id": 1})  # страница была открыта до сохранения
    assert one("SELECT COUNT(*) FROM audit_items")[0] == len(draft)
    assert [r["type"] for r in rows("SELECT type FROM events WHERE type='own_checklist'")] == ["own_checklist"]


@pytest.mark.parametrize("case", ["no_key", "failed", "limit"])
def test_without_ai_owner_does_it_by_hand(owner, monkeypatch, case):
    if case == "no_key":
        monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "")
    if case == "limit":
        monkeypatch.setattr(config, "AI_COMPANY_LIMIT", 0)
    monkeypatch.setattr(drafter, "ask", lambda about, model=None: drafter.FAILED)
    page = owner.post(LIST + "/about", data={"about": STORY})
    assert page.url.path == LIST and "Отметьте сами" in page.text
    if case == "no_key":  # читать рассказ некому, поэтому о нём и не просим
        assert owner.get(LIST + "/about").url.path == LIST and "Рассказать словами" not in page.text
    else:
        assert STORY in owner.get(LIST + "/about").text  # рассказ не пропал
    owner.post(LIST + "/features/coffee", data={"has": "1"})
    assert "Кофемашину помыли по инструкции" in questions("draft")


@pytest.mark.parametrize("about, words", [("", "хотя бы пару слов"), ("   ок   ", "хотя бы пару слов"), ("а" * 1501, "Слишком длинно")])
def test_bad_story(owner, ai, about, words):
    assert words in owner.post(LIST + "/about", data={"about": about}).text
    assert ai == [] and questions("draft") == []


# --- особенности ---

def test_feature_adds_and_removes_only_its_own_untouched_questions(owner):
    owner.post(LIST + "/features/seats", data={"has": "1"})
    owner.post(LIST + "/features/seats", data={"has": "1"})  # второе нажатие ничего не меняет
    assert len(questions("draft")) == 22
    number = one("SELECT id FROM template_items WHERE key='dishes'")[0]
    owner.post(f"{LIST}/items/{number}", data={"question": "Чашки без сколов", "section": "Зал", "points": "3"})
    owner.post(LIST + "/features/seats", data={"has": "0"})
    draft = questions("draft")
    assert "Чашки без сколов" in draft and "Столики протирают после каждого гостя" not in draft and len(draft) == 21
    assert owner.post(LIST + "/features/rocket", data={"has": "1"}).url.path == LIST
    assert len(questions("draft")) == 21


def test_questions_of_one_place_stay_together(owner):
    for feature in catalog.FEATURES:
        owner.post(f"{LIST}/features/{feature.key}", data={"has": "1"})
    places = [r["section"] for r in rows("SELECT section FROM template_items i JOIN templates t ON t.id=i.template_id WHERE t.status='draft' ORDER BY pos")]
    assert list(dict.fromkeys(places)) == list(catalog.SECTIONS) and places == sorted(places, key=catalog.SECTIONS.index)
    assert len(places) == len(catalog.ITEMS) <= checklist.MAX_ITEMS


# --- правка ---

def test_owner_edits_adds_and_removes(owner):
    number = one("SELECT id FROM template_items WHERE key='showcase'")[0]
    page = owner.get(f"{LIST}/items/{number}")
    assert "в санитарных правилах этого нет" in page.text.lower()
    owner.post(f"{LIST}/items/{number}", data={"question": "Ценники новые", "section": "Зал", "points": "10", "need_photo": "1"})
    owner.post(LIST + "/items/new", data={"question": "Печь  выключена на ночь", "section": "Цех", "points": "25", "expiry": "1"})
    mine = one("SELECT * FROM template_items WHERE question='Печь выключена на ночь'")
    assert (mine["critical"], mine["kind"], mine["need_photo"], mine["task_title"]) == (1, "expiry", 1, "Не выполнено: печь выключена на ночь")
    changed = one("SELECT * FROM template_items WHERE question='Ценники новые'")
    assert (changed["points"], changed["critical"], changed["task_title"]) == (10, 0, "Не выполнено: ценники новые")
    owner.post(f"{LIST}/items/{changed['id']}/delete")
    assert "Ценники новые" not in questions("draft") and "Убрали: 1" in owner.get(LIST).text
    owner.post(LIST + "/restore/showcase")
    assert "Витрина чистая, у каждой позиции есть ценник" in questions("draft")
    assert "Витрина чистая, у каждой позиции есть ценник" in questions("ready") and len(questions("ready")) == 20


@pytest.mark.parametrize("data, words", [
    ({"question": " "}, "Напишите, что проверить"), ({"question": "я" * 141}, "до 140 знаков"), ({"points": "7"}, "Выберите раздел"),
    ({"section": "Крыша"}, "Выберите раздел"), ({"question": "вход, зал и столики чистые"}, "уже есть")])
def test_bad_question(owner, data, words):
    page = owner.post(LIST + "/items/new", data={"question": "Новый", "section": "Зал", "points": "3"} | data)
    assert words in page.text and page.url.path == LIST + "/items/new" and questions("draft") == []


def test_list_never_becomes_empty_or_endless(owner):
    for n in range(checklist.MAX_ITEMS - 20 + 3):
        page = owner.post(LIST + "/items/new", data={"question": f"Вопрос {n}", "section": "Зал", "points": "3"})
    assert len(questions("draft")) == checklist.MAX_ITEMS and "до 60 пунктов" in page.text
    for r in rows("SELECT i.id FROM template_items i JOIN templates t ON t.id=i.template_id WHERE t.status='draft'"):
        page = owner.post(f"{LIST}/items/{r['id']}/delete")
    assert len(questions("draft")) == 1 and "Последний пункт" in page.text


def test_back_to_the_ready_twenty(owner):
    owner.post(LIST + "/features/coffee", data={"has": "1"})
    owner.post(LIST + "/save")
    assert len(questions("ready")) == 21
    owner.post(LIST + "/reset")
    assert len(questions("ready")) == 21 and len(questions("draft")) == 20  # сначала черновик, потом сохранение
    owner.post(LIST + "/save")
    assert questions("ready") == [i.question for i in catalog.BASE]


def test_other_network_and_staff_cannot_touch(owner, new_client):
    number = one("SELECT id FROM template_items LIMIT 1")[0]
    stranger = new_client()
    register(stranger, "b@example.com", "Мира")
    assert stranger.get(f"{LIST}/items/{number}").status_code == 404
    assert stranger.post(f"{LIST}/items/{number}/delete").status_code == 404
    assert stranger.post(f"{LIST}/items/{number}", data={"question": "Взлом", "section": "Зал", "points": "3"}).status_code == 404
    staff = new_client()
    enter(staff, "lesnaya", "smena-hleb-3")
    assert staff.get(LIST).url.path == "/my" and staff.post(LIST + "/save").url.path == "/my"


def test_old_base_gets_new_columns(tmp_path, monkeypatch):
    """База первого дня: колонок ещё нет, после запуска они появились, а вопросы целы."""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    con = sqlite3.connect(tmp_path / "app.db")
    con.executescript("CREATE TABLE templates(id INTEGER PRIMARY KEY, company_id INTEGER, name TEXT, status TEXT, created_at TEXT);"
                      "CREATE TABLE template_items(id INTEGER PRIMARY KEY, template_id INTEGER, pos INTEGER, section TEXT, question TEXT, points INTEGER,"
                      " need_photo INTEGER, critical INTEGER, kind TEXT, task_title TEXT);"
                      "INSERT INTO template_items VALUES(1,1,1,'Зал','Свой вопрос',3,0,0,'plain','Сделать');")
    con.close()
    db.init()
    db.init()
    row = one("SELECT question, key FROM template_items")
    assert tuple(row) == ("Свой вопрос", "")
