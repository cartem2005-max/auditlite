"""Балл, уровень, задачи, возвраты и сроки годности внутри проверки."""
import pytest

from app import config, db, service
from test_flow import one, rows, write
from helpers import (audit, clock, image, main_screen, owner_of, quick_disk, quick_passwords, shift_of, start,  # noqa: F401
                               status, upload)


@pytest.mark.parametrize("failed, score, level", [
    ((), 100, "good"),
    ((6,), 90, "good"),
    ((6, 1), 87, "mid"),
    ((6, 11, 12), 70, "mid"),
    ((6, 11, 12, 1), 67, "bad"),
    ((3,), 75, "bad"),
    ((3, 5, 8, 10), 0, "bad"),
    ((3, 5, 8, 10, 13, 20), 0, "bad"),  # ниже нуля не уходит
])
def test_score_and_colour(new_client, failed, score, level):
    client = owner_of(new_client)
    audit(client, no=failed)
    shown = main_screen()
    assert (shown["score"], shown["level"]) == (score, level)
    assert one("SELECT COUNT(*) FROM tasks")[0] == len(failed)


def test_nothing_applies_means_no_score(new_client):
    client = owner_of(new_client)
    audit(client, na=range(1, 21))
    assert one("SELECT score FROM audits")[0] is None and main_screen()["level"] == "none"
    for path in ("/app", "/app/points/1", "/app/audits/1/result"):
        assert client.get(path).status_code == 200, path


def test_report_without_score_has_no_program_words(new_client):
    client = owner_of(new_client)
    audit(client, na=range(1, 21))
    assert "None" not in client.get("/r/" + one("SELECT report_token FROM audits")[0]).text


@pytest.fixture
def two_dangers(new_client, picture):
    """Два опасных нарушения отправлены в пекарню, смена вошла."""
    client = owner_of(new_client)
    audit(client, no=(3, 5), send=True)
    return client, shift_of(new_client), picture


def test_photo_alone_does_not_give_points_back(two_dangers):
    _, shift, picture = two_dangers
    shift.post("/my/tasks/1", files=picture)
    shift.post("/my/tasks/2", files=picture)
    assert (main_screen()["score"], main_screen()["critical"]) == (50, True)


def test_one_accepted_of_two_dangers_keeps_bakery_red(two_dangers):
    client, shift, picture = two_dangers
    shift.post("/my/tasks/1", files=picture)
    client.post("/app/tasks/1/accept")
    assert (main_screen()["score"], main_screen()["level"]) == (75, "bad")


def test_returned_three_times_is_still_one_task(two_dangers):
    client, shift, picture = two_dangers
    for n in range(3):
        shift.post("/my/tasks/1", files=picture)
        client.post("/app/tasks/1/reopen", data={"comment": f"раз {n}"})
        assert status() == "open"
    assert "раз 2" in shift.get("/my/audits/1").text and "раз 1" not in shift.get("/my/audits/1").text
    shift.post("/my/tasks/1", files=picture)
    client.post("/app/tasks/1/accept")
    assert status() == "closed" and one("SELECT COUNT(*) FROM photos WHERE task_id=1")[0] == 4
    assert one("SELECT COUNT(*) FROM tasks")[0] == 2


def test_after_return_an_old_photo_is_not_enough(two_dangers):
    client, shift, picture = two_dangers
    shift.post("/my/tasks/1", files=picture)
    client.post("/app/tasks/1/reopen", data={"comment": "не то"})
    assert "Фото пустое" in shift.post("/my/tasks/1", files=upload(b"")).text
    con = db.connect()
    with pytest.raises(ValueError, match="Нужно фото"):
        service.submit_task(con, con.execute("SELECT * FROM tasks WHERE id=1").fetchone())
    con.close()
    assert status() == "open"


@pytest.mark.parametrize("comment", ["", "   ", "\n\t"])
def test_return_without_reason_is_refused(two_dangers, comment):
    client, shift, picture = two_dangers
    shift.post("/my/tasks/1", files=picture)
    assert "Напишите, что переделать" in client.post("/app/tasks/1/reopen", data={"comment": comment}).text
    assert status() == "review"


def test_long_reason_is_cut_not_lost(two_dangers):
    client, shift, picture = two_dangers
    shift.post("/my/tasks/1", files=picture)
    client.post("/app/tasks/1/reopen", data={"comment": "я" * 2000})
    assert len(one("SELECT return_comment FROM tasks WHERE id=1")[0]) == 500


def test_accepted_work_can_be_returned_and_points_go_away(two_dangers):
    client, shift, picture = two_dangers
    for task in (1, 2):
        shift.post(f"/my/tasks/{task}", files=picture)
        client.post(f"/app/tasks/{task}/accept")
    assert main_screen()["score"] == 100
    client.post("/app/tasks/1/reopen", data={"comment": "опять"})
    assert main_screen()["score"] == 75 and one("SELECT closed_at FROM tasks WHERE id=1")[0] is None


def test_accept_needs_a_photo_and_works_once(two_dangers):
    client, shift, picture = two_dangers
    assert "пока нечего" in client.post("/app/tasks/1/accept").text and status() == "open"
    shift.post("/my/tasks/1", files=picture)
    client.post("/app/tasks/1/accept")
    closed = one("SELECT closed_at FROM tasks WHERE id=1")[0]
    assert "Уже принято" in client.post("/app/tasks/1/accept").text
    assert one("SELECT closed_at FROM tasks WHERE id=1")[0] == closed


def test_photos_from_two_phones_both_reach_the_checker(two_dangers):
    """Раньше второе фото молча стирало первое."""
    client, shift, picture = two_dangers
    names = lambda: [r["filename"] for r in rows("SELECT filename FROM photos WHERE task_id=1 ORDER BY id")]  # noqa: E731
    shift.post("/my/tasks/1", files=picture)
    shift.post("/my/tasks/1", files=picture)
    first, second = names()
    page = client.get("/app/tasks/1").text
    assert page.index(second) < page.index(first) and page.count("Ещё фото</span>") == 1  # свежее первым
    client.post("/app/tasks/1/reopen", data={"comment": "грязно"})
    shift.post("/my/tasks/1", files=picture)
    page = client.get("/app/tasks/1").text
    assert names()[2] in page and first not in page and second not in page  # после возврата старые не мешают
    client.post("/app/tasks/1/accept")
    assert status() == "closed"


def test_bakery_cannot_send_photos_without_end(two_dangers):
    client, shift, picture = two_dangers
    for _ in range(config.FIXES_PER_TASK):
        shift.post("/my/tasks/1", files=picture)
    assert "Фото уже у проверяющего" in shift.post("/my/tasks/1", files=picture).text
    assert one("SELECT COUNT(*) FROM photos WHERE task_id=1")[0] == config.FIXES_PER_TASK
    client.post("/app/tasks/1/reopen", data={"comment": "ещё раз"})
    shift.post("/my/tasks/1", files=picture)
    assert status() == "review"


def test_returned_expired_product_is_still_due_today(new_client, picture, clock):
    client = owner_of(new_client)
    audit_id = start(client)
    client.post(f"/app/audits/{audit_id}/4/photo", files=picture)
    client.post(f"/app/audits/{audit_id}/4/expiry", data={"use_by": "2026-12-20"})
    for item in rows("SELECT pos FROM audit_items WHERE pos!=4"):
        write("UPDATE audit_items SET answer='na' WHERE pos=?", item["pos"])
    client.post(f"/app/audits/{audit_id}/finish")
    client.post(f"/app/audits/{audit_id}/send")
    assert one("SELECT due_at FROM tasks")[0] == "2026-12-23T20:00"
    shift_of(new_client).post("/my/tasks/1", files=picture)
    client.post("/app/tasks/1/reopen", data={"comment": "на полке всё ещё лежит"})
    assert one("SELECT due_at FROM tasks")[0] == "2026-12-23T20:00"


@pytest.mark.parametrize("path, data", [
    ("1", {"answer": "no"}),
    ("2/photo", {}),
    ("4/expiry", {"use_by": "2026-01-01"}),
    ("4/expiry/1/delete", {}),
    ("2/photo/1/delete", {}),
])
def test_finished_audit_cannot_be_changed(new_client, picture, path, data):
    client = owner_of(new_client)
    audit_id = start(client)
    client.post(f"/app/audits/{audit_id}/2/photo", files=picture)
    client.post(f"/app/audits/{audit_id}/4/photo", files=picture)
    client.post(f"/app/audits/{audit_id}/4/expiry", data={"use_by": "2099-01-01"})  # слишком далеко, не записывается
    client.post(f"/app/audits/{audit_id}/4/expiry", data={"use_by": "2027-01-20"})
    for item in rows("SELECT pos, need_photo, id, answer FROM audit_items"):
        if not item["answer"]:
            write("UPDATE audit_items SET answer='na' WHERE id=?", item["id"])
    client.post(f"/app/audits/{audit_id}/finish")

    def state():
        return [tuple(r) for table in ("audits", "audit_items", "photos", "expiry_reads", "tasks")
                for r in rows(f"SELECT * FROM {table} ORDER BY id")]

    before = state()
    assert before
    client.post(f"/app/audits/{audit_id}/{path}", data=data, files=picture if path.endswith("photo") else None)
    assert state() == before


def test_checklist_edit_does_not_rewrite_history(new_client):
    client = owner_of(new_client)
    audit(client, no=(3,))
    write("UPDATE template_items SET question='Новый вопрос', points=1 WHERE pos=3")
    page = client.get("/r/" + one("SELECT report_token FROM audits")[0]).text
    assert "Новый вопрос" not in page and "минус 25" in page.lower()


def test_mistaken_expired_date_can_be_taken_back(new_client):
    client = owner_of(new_client)
    audit_id = start(client)
    here = f"/app/audits/{audit_id}/4"

    def answer():
        return one("SELECT answer FROM audit_items WHERE pos=4")[0]

    client.post(here + "/expiry", data={"product": "Эклер", "use_by": "2027-01-20"})
    client.post(here + "/expiry", data={"product": "Торт", "use_by": "2026-01-20"})
    assert answer() == "no"
    client.post(here + "/expiry/2/delete")
    assert answer() == "yes"
    client.post(here + "/expiry/1/delete")
    assert answer() is None


@pytest.mark.parametrize("use_by", ["", "24.12.2026", "2026-13-01", "2026-02-30", "вчера", "0001-01-01"])
def test_unreadable_manual_date_writes_nothing(new_client, use_by):
    client = owner_of(new_client)
    audit_id = start(client)
    page = client.post(f"/app/audits/{audit_id}/4/expiry", data={"use_by": use_by})
    assert page.status_code == 200 and page.url.path == f"/app/audits/{audit_id}/4"
    assert one("SELECT COUNT(*) FROM expiry_reads")[0] == 0


@pytest.mark.parametrize("path, data, words", [
    ("1/expiry", {"use_by": "2026-01-01"}, "срок не нужен"),
    ("1", {"answer": "maybe"}, "Отметьте «Да» или «Нет»"),
])
def test_wrong_kind_of_answer_is_refused(new_client, path, data, words):
    client = owner_of(new_client)
    audit_id = start(client)
    assert words in client.post(f"/app/audits/{audit_id}/{path}", data=data).text


@pytest.mark.parametrize("pos", [0, 21, -1, 10 ** 25])
def test_question_that_does_not_exist(new_client, pos):
    client = owner_of(new_client)
    audit_id = start(client)
    assert client.get(f"/app/audits/{audit_id}/{pos}").status_code == 404
    assert client.post(f"/app/audits/{audit_id}/{pos}", data={"answer": "yes"}).status_code == 404


def test_report_starts_with_what_is_wrong(new_client):
    """В отчёте сначала нарушения с задачами, тяжёлые выше, остальное свёрнуто."""
    client = owner_of(new_client)
    audit(client, no=(2, 3))
    page = client.get("/r/" + one("SELECT report_token FROM audits")[0]).text
    bad = [r["question"] for r in rows("SELECT question FROM audit_items WHERE answer='no' ORDER BY points DESC, pos")]
    good = one("SELECT question FROM audit_items WHERE answer='yes' ORDER BY pos")[0]
    folded = page.index("<details>")
    assert "Что не так: 2" in page and page.index(bad[0]) < page.index(bad[1]) < folded < page.index(good)
    assert page[:folded].count("Задача: до ") == 2 and "В порядке: " in page


def test_accepting_one_of_two_does_not_finish_twice(new_client):
    client = owner_of(new_client)
    audit(client, no=(2, 3))
    client.post("/app/audits/1/send")
    write("UPDATE tasks SET status='closed' WHERE id=(SELECT MIN(id) FROM tasks)")
    page = client.get("/app/audits/1/result").text
    assert "Принято: 1 из 2" in page and "Проверка закончена" not in page and "Передать пекарне" not in page


def test_report_shows_the_fix_only_when_accepted(new_client):
    client = owner_of(new_client)
    audit(client, no=(2,))
    client.post("/app/audits/1/send")
    task = one("SELECT id FROM tasks")[0]
    write("INSERT INTO photos(company_id,task_id,filename,created_at) VALUES(1,?,'stalo.jpg','2026-12-24T09:00:00+00:00')", task)
    link = "/r/" + one("SELECT report_token FROM audits")[0]
    assert "stalo.jpg" not in client.get(link).text
    write("UPDATE tasks SET status='closed'")
    page = client.get(link).text
    assert "stalo.jpg" in page and "Стало" in page and "Задача: принято" in page
