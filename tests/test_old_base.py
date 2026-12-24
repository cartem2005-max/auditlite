"""База, созданная прежним кодом: номера удалённых строк больше не выдаются, данные и связи на месте."""
import re

import pytest

from app import config, db
from helpers import audit, owner_of, quick_disk, quick_passwords, shift_of, start  # noqa: F401
from test_flow import one, rows

TABLES = ("companies", "users", "points", "templates", "template_items", "audits", "audit_items", "tasks", "photos", "expiry_reads", "events")


def everything() -> dict:
    return {table: [tuple(r) for r in rows(f"SELECT * FROM {table} ORDER BY 1")] for table in TABLES}


@pytest.fixture
def old(new_client, picture, monkeypatch):
    """Сеть с проверками, фото, датами и задачами в базе прежнего вида."""
    with monkeypatch.context() as was:
        was.setattr(db, "SCHEMA", db.SCHEMA.replace(" AUTOINCREMENT", ""))
        was.setattr(db, "COUNTED", ())
        owner = owner_of(new_client)
        first = audit(owner, no=(3, 5), send=True)
        second = start(owner)
        owner.post(f"/app/audits/{second}/4/photo", files=picture)
        owner.post(f"/app/audits/{second}/4/expiry", data={"product": "Торт", "use_by": "2020-01-01"})
        shift_of(new_client).post("/my/tasks/1", files=picture)
    assert "AUTOINCREMENT" not in one("SELECT sql FROM sqlite_master WHERE name='audits'")[0]
    return owner, first, second


def test_old_base_is_moved_without_losses(old):
    before = everything()
    assert before["photos"] and before["tasks"] and before["audits"]
    db.init()
    assert everything() == before
    for table in db.COUNTED:
        made = one("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", table)[0]
        assert "AUTOINCREMENT" in made and "_new" not in made
    con = db.connect()
    assert not con.execute("PRAGMA foreign_key_check").fetchall() and con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    con.close()


def test_links_between_tables_still_work(old):
    """Удалили проверку: её пункты, фото и даты уходят вместе с ней, чужие остаются."""
    owner, first, second = old
    db.init()
    owner.post(f"/app/audits/{second}/delete")
    assert not rows("SELECT 1 FROM audit_items WHERE audit_id=?", second) and not rows("SELECT 1 FROM expiry_reads")
    assert rows("SELECT 1 FROM audit_items WHERE audit_id=?", first) and len(rows("SELECT 1 FROM photos WHERE task_id=1")) == 1
    assert start(owner) == second + 1


def test_second_start_changes_nothing(old):
    db.init()
    shape = [tuple(r) for r in rows("SELECT type, name, sql FROM sqlite_master ORDER BY name")]
    before = everything()
    db.init()
    assert everything() == before and [tuple(r) for r in rows("SELECT type, name, sql FROM sqlite_master ORDER BY name")] == shape


def test_new_and_moved_base_have_the_same_shape(old, tmp_path, monkeypatch):
    db.init()

    def shape():
        return {r["name"]: re.sub(r'[\s"]+', "", r["sql"] or "") for r in rows("SELECT name, sql FROM sqlite_master WHERE type='table'")}

    moved = shape()
    (tmp_path / "fresh").mkdir()
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "fresh")
    db.init()
    assert shape() == moved


def test_broken_move_leaves_the_base_as_it_was(old, monkeypatch):
    """Перенос оборвался посередине: прежняя база цела, в следующий раз он начнётся заново."""
    before = everything()
    con = db.connect()
    con.execute("CREATE TABLE audits_new(x)")  # такое имя занято, перенос первой же таблицы не пройдёт
    con.commit()
    con.close()
    with pytest.raises(db.sqlite3.OperationalError):
        db.init()
    assert everything() == before
    con = db.connect()
    con.execute("DROP TABLE audits_new")
    con.commit()
    con.close()
    db.init()
    assert everything() == before
