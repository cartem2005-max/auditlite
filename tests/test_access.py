"""Чужие сети, чужие пекарни, две роли, ссылка на отчёт."""
import shutil

import pytest

from app import db
from test_flow import one, rows, write
from helpers import audit, owner_of, quick_disk, quick_passwords, shift_of, start, status  # noqa: F401


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    """Две сети собираются один раз, дальше каждый тест получает свою копию базы: иначе файл идёт почти минуту."""
    return {"dir": tmp_path_factory.mktemp("two"), "cookies": []}


@pytest.fixture
def two_networks(new_client, picture, made, tmp_path):
    """У сети A отправленная проверка с задачей в review и незавершённая проверка. B своя отдельная сеть."""
    if made["cookies"]:
        shutil.copytree(made["dir"], tmp_path, dirs_exist_ok=True)
        clients = [new_client() for _ in range(3)]
        for client, sid in zip(clients, made["cookies"]):
            client.cookies.set("sid", sid)
        return clients
    a = owner_of(new_client)
    audit(a, no=(3,), send=True)
    shift_of(new_client).post("/my/tasks/1", files=picture)
    a.post("/app/audits", data={"point_id": 1, "template_id": 1})
    a.post("/app/audits/2/2/photo", files=picture)
    a.post("/app/audits/2/4/expiry", data={"use_by": "2027-01-20"})
    b = owner_of(new_client, "b@example.com", "Полевая")
    clients = [a, b, shift_of(new_client, "polevaya")]
    shutil.copytree(tmp_path / "photos", made["dir"] / "photos", dirs_exist_ok=True)
    con = db.connect()
    con.execute("VACUUM INTO ?", (str(made["dir"] / "app.db"),))
    con.close()
    made["cookies"] += [c.cookies.get("sid") for c in clients]
    return clients


def snapshot():
    tables = ("companies", "users", "points", "audits", "audit_items", "tasks", "photos", "expiry_reads")
    return [tuple(r) for table in tables for r in rows(f"SELECT * FROM {table} ORDER BY id")]


GETS = ["/app/points/1", "/app/audits/1/result", "/app/audits/2/finish", "/app/audits/2/1", "/app/audits/1/review",
        "/app/tasks/1"]
POSTS = [("/app/points/1/password", {"password": "vzlom-hleb-5"}), ("/app/audits/2/finish", {}),
         ("/app/audits/1/send", {}), ("/app/audits/1/link", {}), ("/app/audits/2/1", {"answer": "no"}),
         ("/app/audits/2/4/expiry", {"use_by": "2026-01-01"}), ("/app/audits/2/4/expiry/1/delete", {}),
         ("/app/audits/2/2/photo/3/delete", {}), ("/app/audits/2/4/read", {}), ("/app/tasks/1/accept", {}),
         ("/app/tasks/1/reopen", {"comment": "чужой"})]


@pytest.mark.parametrize("path", GETS)
def test_other_network_cannot_look(two_networks, path):
    a, b, _ = two_networks
    assert a.get(path).status_code == 200 and b.get(path).status_code == 404


@pytest.mark.parametrize("path, data", POSTS)
def test_outsiders_cannot_press_checker_buttons(two_networks, new_client, path, data):
    """Чужой проверяющий получает 404, своя пекарня уходит к себе, гость на вход. В базе ничего не меняется."""
    _, stranger, _ = two_networks
    shift, guest = shift_of(new_client), new_client()
    before = snapshot()
    assert stranger.post(path, data=data).status_code == 404
    assert shift.post(path, data=data).url.path == "/my"
    assert guest.post(path, data=data).url.path == "/login"
    assert snapshot() == before


@pytest.mark.parametrize("path", ["/my/audits/1", "/my/tasks/1"])
def test_other_networks_bakery_sees_nothing(two_networks, path):
    _, _, other_shift = two_networks
    assert other_shift.get(path).status_code == 404


def test_nobody_without_login_sends_a_fix(two_networks, new_client):
    before = snapshot()
    assert new_client().post("/my/tasks/1").url.path == "/login"
    assert snapshot() == before


def test_neighbour_bakery_of_same_network_sees_nothing(new_client, picture):
    owner = owner_of(new_client)
    owner.post("/app/points", data={"name": "Мира", "password": "mira-hleb-4"})
    audit(owner, no=(3,), send=True)
    neighbour = shift_of(new_client, "mira", "mira-hleb-4")
    assert neighbour.get("/my/audits/1").status_code == neighbour.get("/my/tasks/1").status_code == 404
    assert neighbour.post("/my/tasks/1", files=picture).status_code == 404 and status() == "open"


@pytest.mark.parametrize("point, template", [(2, 1), (1, 2), (99, 1), (1, 99), (10 ** 25, 1)])
def test_audit_cannot_start_on_foreign_or_missing_things(new_client, point, template):
    owner = owner_of(new_client)
    owner_of(new_client, "b@example.com", "Полевая")
    owner.post("/app/audits", data={"point_id": point, "template_id": template})
    assert one("SELECT COUNT(*) FROM audits")[0] == 0


def test_own_address_with_foreign_photo_and_date_numbers(two_networks):
    """Свой адрес, а номер фото и даты чужие: чужое остаётся на месте."""
    _, b, _ = two_networks
    b.post("/app/audits", data={"point_id": 2, "template_id": 2})
    before = snapshot()
    b.post("/app/audits/3/4/expiry/1/delete")
    b.post("/app/audits/3/2/photo/3/delete")
    assert snapshot() == before


def test_only_the_newest_report_link_works(new_client):
    owner = owner_of(new_client)
    audit(owner)
    links = [one("SELECT report_token FROM audits")[0]]
    for _ in range(2):
        owner.post("/app/audits/1/link")
        links.append(one("SELECT report_token FROM audits")[0])
    assert [new_client().get("/r/" + link).status_code for link in links] == [404, 404, 200]


def test_report_of_unfinished_audit_is_closed_even_for_the_owner(new_client):
    owner = owner_of(new_client)
    start(owner)
    assert owner.get("/r/" + one("SELECT report_token FROM audits")[0]).status_code == 404


def test_old_cookie_is_useless_after_logout(new_client):
    owner, thief = owner_of(new_client), new_client()
    cookie = owner.cookies.get("sid")
    owner.post("/logout")
    thief.cookies.set("sid", cookie)
    assert thief.get("/app").url.path == "/login"


def test_typed_code_is_shown_as_text(new_client, picture):
    owner = owner_of(new_client)
    bad = "<img src=x onerror=alert(1)>"
    audit_id = start(owner)
    owner.post(f"/app/audits/{audit_id}/4/photo", files=picture)
    owner.post(f"/app/audits/{audit_id}/4/expiry", data={"product": bad, "use_by": "2027-01-20"})
    owner.post(f"/app/audits/{audit_id}/1", data={"answer": "no", "comment": bad})
    for item in rows("SELECT id FROM audit_items WHERE answer IS NULL"):
        write("UPDATE audit_items SET answer='na' WHERE id=?", item["id"])
    owner.post(f"/app/audits/{audit_id}/finish")
    owner.post(f"/app/audits/{audit_id}/send")
    shift = shift_of(new_client)
    shift.post("/my/tasks/1", files=picture)
    owner.post("/app/tasks/1/reopen", data={"comment": bad})
    report = "/r/" + one("SELECT report_token FROM audits")[0]
    for page in (owner.get(report), owner.get("/app/tasks/1"), shift.get("/my/audits/1"), shift.get("/my/tasks/1")):
        assert page.status_code == 200 and bad not in page.text
