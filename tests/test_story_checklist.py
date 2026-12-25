"""Чек-лист в жизни сети: свои пункты, удаление, порядок, источники, что попадает в уже начатую проверку."""
import pytest

from app import catalog
from helpers import audit, fill, quick_disk, quick_passwords, start  # noqa: F401
from stories import no_background, invariants, network, tasks  # noqa: F401
from test_flow import one, rows

LIST = "/app/checklist"


def ready():
    return [r["question"] for r in rows("SELECT i.question FROM template_items i JOIN templates t ON t.id=i.template_id "
                                        "WHERE t.status='ready' ORDER BY i.pos")]


def item_id(question, status="ready"):
    return one("SELECT i.id FROM template_items i JOIN templates t ON t.id=i.template_id WHERE t.status=? AND i.question=?", status, question)[0]


def add(owner, question, section="Зал", points=10, **extra):
    return owner.post(LIST + "/items/new", data={"question": question, "section": section, "points": points, **extra})


def asked(audit_id):
    return [r["question"] for r in rows("SELECT question FROM audit_items WHERE audit_id=? ORDER BY pos", audit_id)]


def test_started_check_keeps_the_old_list_the_next_one_gets_the_new(new_client):
    owner = network(new_client, "Лесная", "Мира")
    first = start(owner, 1)
    gone = ready()[0]
    add(owner, "Вывеска горит")
    owner.post(f"{LIST}/items/{item_id(gone)}/delete")
    assert "Вывеска горит" not in ready() and gone in ready()  # пока черновик, проверки по прежнему
    middle = start(owner, 2)
    assert asked(middle) == asked(first)
    owner.post(f"/app/audits/{middle}/delete")
    owner.post(LIST + "/save")
    assert asked(first)[0] == gone and "Вывеска горит" not in asked(first)
    second = start(owner, 2)
    assert "Вывеска горит" in asked(second) and gone not in asked(second) and len(asked(second)) == 20
    fill(first)
    fill(second, no=(asked(second).index("Вывеска горит") + 1,))
    for n in (first, second):
        owner.post(f"/app/audits/{n}/finish")
    assert [t["title"] for t in tasks()] == ["Не выполнено: вывеска горит"]
    invariants()


def test_own_question_lands_in_its_section(new_client):
    owner = network(new_client, "Лесная")
    for section in reversed(catalog.SECTIONS):
        add(owner, f"Свой пункт: {section}", section)
    owner.post(LIST + "/save")
    audit_id = start(owner)
    order = [r["section"] for r in rows("SELECT section FROM audit_items WHERE audit_id=? ORDER BY pos", audit_id)]
    assert order == sorted(order, key=catalog.SECTIONS.index)
    assert [r["pos"] for r in rows("SELECT pos FROM audit_items ORDER BY pos")] == list(range(1, 25))


def test_positions_stay_without_holes_after_many_edits(new_client):
    owner = network(new_client, "Лесная")
    for question in ready()[::3]:
        owner.post(f"{LIST}/items/{item_id(question)}/delete")
    for n in range(3):
        add(owner, f"Новый {n}", catalog.SECTIONS[n])
    owner.post(LIST + "/save")
    assert [r["pos"] for r in rows("SELECT pos FROM template_items ORDER BY pos")] == list(range(1, len(ready()) + 1))
    audit_id = start(owner)
    assert owner.get(f"/app/audits/{audit_id}/{len(ready())}").status_code == 200
    assert owner.get(f"/app/audits/{audit_id}/{len(ready()) + 1}").status_code == 404


def test_one_question_list_works_end_to_end(new_client, picture):
    owner = network(new_client, "Лесная")
    for question in ready()[1:]:
        owner.post(f"{LIST}/items/{item_id(question, 'ready')}/delete")
    owner.post(LIST + "/save")
    assert len(ready()) == 1
    audit_id = start(owner)
    page = owner.post(f"/app/audits/{audit_id}/1", data={"answer": "no"})
    assert page.url.path.endswith("/finish")
    owner.post(f"/app/audits/{audit_id}/finish")
    assert len(tasks()) == 1 and "Пунктов: 1" in owner.get("/app").text
    invariants()


def test_edited_question_changes_the_task_title_from_now_on(new_client):
    owner = network(new_client, "Лесная")
    audit(owner, no=(6,))
    old = tasks()[0]["title"]
    question = ready()[5]
    owner.post(f"{LIST}/items/{item_id(question)}", data={"question": "Состав висит на стене", "section": "Зал", "points": 10})
    owner.post(LIST + "/save")
    audit(owner, no=(ready().index("Состав висит на стене") + 1,))
    assert sorted(t["title"] for t in tasks()) == sorted([old, "Не выполнено: состав висит на стене"])
    assert question in asked(1) and question not in asked(2)


def test_own_expiry_question_asks_for_a_date(new_client, picture):
    owner = network(new_client, "Лесная")
    add(owner, "Дрожжи в сроке", "Цех", 25, expiry="1")
    owner.post(LIST + "/save")
    audit_id = start(owner)
    pos = asked(audit_id).index("Дрожжи в сроке") + 1
    here = f"/app/audits/{audit_id}/{pos}"
    assert "Снять дату" in owner.get(here).text
    assert one("SELECT need_photo, kind FROM audit_items WHERE audit_id=? AND pos=?", audit_id, pos)[:] == (1, "expiry")
    owner.post(here + "/expiry", data={"product": "Дрожжи", "use_by": "2020-01-01"})
    assert one("SELECT answer FROM audit_items WHERE pos=?", pos)[0] is None  # дата из глубокой древности: переспрашиваем


def test_the_source_of_a_base_question_is_shown_while_editing(new_client):
    owner = network(new_client, "Лесная")
    for question in ready()[:6]:
        item = next(i for i in catalog.BASE if i.question == question)
        page = owner.get(f"{LIST}/items/{item_id(question)}").text
        assert item.source.split(",")[0] in page, question


def test_removed_question_is_listed_and_can_be_returned(new_client):
    owner = network(new_client, "Лесная")
    question = ready()[0]
    owner.post(f"{LIST}/items/{item_id(question)}/delete")
    page = owner.get(LIST).text
    assert "Убрали: 1" in page and question in page
    owner.post(LIST + "/restore/hall")
    owner.post(LIST + "/restore/hall")  # второе нажатие
    owner.post(LIST + "/save")
    assert ready().count(question) == 1 and len(ready()) == 20


def test_discard_keeps_what_works(new_client):
    owner = network(new_client, "Лесная")
    before = ready()
    add(owner, "Лишнее")
    owner.post(LIST + "/discard")
    owner.post(LIST + "/save")  # кнопка с открытой ранее страницы
    assert ready() == before and not rows("SELECT * FROM templates WHERE status='draft'")


def test_two_networks_edit_their_lists_apart(new_client):
    mine = network(new_client, "Лесная")
    theirs = network(new_client, "Мира", email="b@example.com")
    add(mine, "Только у меня")
    mine.post(LIST + "/save")
    assert "Только у меня" not in theirs.get(LIST).text
    second = one("SELECT id FROM templates WHERE company_id=2")[0]
    third = theirs.post("/app/audits", data={"point_id": 1, "template_id": second})
    assert third.status_code == 404 and mine.post("/app/audits", data={"point_id": 1, "template_id": second}).url.path == "/app"
    assert not rows("SELECT * FROM audits")
