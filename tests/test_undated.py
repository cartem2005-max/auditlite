"""На упаковке нет срока: проверяющий нажимает одну кнопку, пекарня получает задачу."""
import pytest

from app import db
from test_flow import one, register

HERE = "/app/audits/1/4"


@pytest.fixture
def item(new_client, picture):
    client = new_client()
    register(client)
    client.post("/app/audits", data={"point_id": 1, "template_id": 1})
    client.post(HERE + "/photo", files=picture)
    return client


def mark(client, product="Торт", **more):
    return client.post(HERE + "/expiry", data={"product": product, "use_by": "", "undated": "1", **more}).text


def test_the_button_makes_it_a_violation(item):
    assert "На упаковке нет срока" in item.get(HERE).text
    page = mark(item)
    assert "Верно, срока нет" in page and "Торт" in page and "Убрать продукт, на котором нет срока" in page and "годен до" not in page
    assert one("SELECT answer FROM audit_items WHERE pos=4")[0] == "no"
    assert tuple(one("SELECT state, use_by, photo_id FROM expiry_reads")) == ("undated", "", 1)


def test_it_cannot_be_answered_yes(item):
    mark(item)
    assert "есть продукт без срока" in item.post(HERE, data={"answer": "yes"}).text
    assert one("SELECT answer FROM audit_items WHERE pos=4")[0] == "no"


def test_a_mistake_can_be_taken_back(item):
    mark(item)
    page = item.post(HERE + "/expiry/1/delete").text
    assert "Какая дата на упаковке?" in page and one("SELECT answer FROM audit_items WHERE pos=4")[0] is None


def test_a_date_entered_later_wins(item):
    mark(item)
    item.post(HERE + "/expiry", data={"product": "Торт", "use_by": "2027-01-20", "photo": 1})
    assert one("SELECT COUNT(*) FROM expiry_reads")[0] == 1 and one("SELECT answer FROM audit_items WHERE pos=4")[0] == "yes"


def test_pressed_twice_is_one_product(item):
    mark(item), mark(item)
    assert one("SELECT COUNT(*) FROM expiry_reads")[0] == 1


def test_without_a_photo_there_is_nothing_to_show_the_bakery(item):
    item.post(HERE + "/photo/1/delete")
    assert "Сначала снимите упаковку" in mark(item) and one("SELECT COUNT(*) FROM expiry_reads")[0] == 0


def test_plain_question_has_no_dates(item, picture):
    item.post("/app/audits/1/1/photo", files=picture)
    assert "срок не нужен" in item.post("/app/audits/1/1/expiry", data={"undated": "1"}).text


@pytest.mark.parametrize("second, title, details", [
    (None, "Убрать продукт, на котором нет срока", "Торт: на упаковке нет срока"),
    ("2026-01-10", None, "Торт: на упаковке нет срока; Сливки: просрочено")])
def test_the_bakery_gets_a_task(item, picture, second, title, details):
    mark(item)
    if second:
        item.post(HERE + "/photo", files=picture)
        page = item.post(HERE + "/expiry", data={"product": "Сливки", "use_by": second}).text
        assert "просрочено: 1, без срока: 1" in page and "Верно, есть просрочка" in page
    con = db.connect()
    try:
        con.execute("UPDATE audit_items SET answer='na' WHERE pos<>4")
        con.commit()
    finally:
        con.close()
    item.post("/app/audits/1/finish")
    task = one("SELECT title, details, due_at FROM tasks")
    assert task["title"] == (title or one("SELECT task_title FROM audit_items WHERE pos=4")[0]) and task["details"].startswith(details)
    report = item.get("/r/" + one("SELECT report_token FROM audits")[0]).text
    assert "Торт: на упаковке нет срока" in report


def test_every_search_by_bakery_has_an_index(new_client):
    new_client()
    con = db.connect()
    try:
        found = {r["name"] for r in con.execute("SELECT name FROM sqlite_master WHERE type='index' AND sql IS NOT NULL")}
    finally:
        con.close()
    assert {"photos_audit_item_id", "expiry_reads_audit_item_id", "audits_point_id", "tasks_point_id"} <= found
