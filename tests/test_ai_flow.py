"""Сбои ИИ (сеть не трогаем), одновременные нажатия, старая база, копии."""
import sqlite3
import threading
from types import SimpleNamespace

import anthropic
import httpx2 as httpx
import pytest

from app import backup, config, db, photos, reader, service
from app.expiry import Label
from test_flow import one, register, rows, write
from helpers import (audit, clock, image, owner_of, quick_disk, quick_passwords, shift_of, start, status,  # noqa: F401
                               upload)
from test_reader import reading

ASKED = httpx.Request("POST", "https://example.invalid")


def answered(code):
    return anthropic.APIStatusError("x", response=httpx.Response(code, request=ASKED), body=None)


def fake_claude(monkeypatch, outcome):
    """Вместо настоящего клиента: бросает ошибку или отдаёт готовый ответ."""
    class Fake:
        def __init__(self, **_):
            self.messages = self

        def parse(self, **_):
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

    monkeypatch.setattr(reader.anthropic, "Anthropic", Fake)


def reply(stop="end_turn", parsed=None):
    return SimpleNamespace(stop_reason=stop, parsed_output=parsed,
                           usage=SimpleNamespace(input_tokens=10, output_tokens=2))


@pytest.mark.parametrize("outcome", [
    answered(401), answered(429), answered(500), answered(529), anthropic.APIConnectionError(request=ASKED),
    anthropic.APITimeoutError(request=ASKED), ValueError("кривой ответ"), reply("max_tokens"), reply("refusal"), reply(),
], ids=["401", "429", "500", "529", "нет связи", "таймаут", "кривой", "обрезан", "отказ", "пусто"])
def test_any_ai_trouble_means_type_it_yourself(monkeypatch, outcome):
    fake_claude(monkeypatch, outcome)
    got = reader.read(b"x")
    assert got.status == "failed" and got.label is None and "сами" in got.why


def test_unusual_sdk_error_is_also_quiet(monkeypatch):
    fake_claude(monkeypatch, anthropic.APIResponseValidationError(httpx.Response(200, request=ASKED), None))
    assert reader.read(b"x").status == "failed"


def test_seats_are_returned_after_errors(monkeypatch):
    fake_claude(monkeypatch, answered(500))
    monkeypatch.setattr(reader, "WAIT", .05)
    assert [reader.read(b"x").status for _ in range(10)] == ["failed"] * 10
    fake_claude(monkeypatch, reply(parsed=reading(status="no_date", raw_text="")))
    assert reader.read(b"x").status == "no_date"


@pytest.mark.parametrize("raw, day, status", [
    ("годен до 21 декабря 2026", "2026-12-21", "found"),  # месяц словами
    ("21.12.26", "2026-12-21", "found"),
    ("21.12.26", "2026-12-28", "unreadable"),
    ("21.12.26", "2028-12-21", "unreadable"),
])
def test_ai_date_must_be_visible_in_its_own_text(raw, day, status):
    assert reader.to_result(reading(status="found", raw_text=raw, use_by_date=day)).status == status


def test_ai_cannot_change_the_month():
    assert reader.to_result(reading(status="found", raw_text="годен до 21.12.26", use_by_date="2026-03-21")).label is None


@pytest.fixture
def at_date(new_client, picture, monkeypatch, clock):
    """Открыт пункт про срок, фото снято, ключ как будто есть. Сегодня 23.12.2026."""
    owner, calls = owner_of(new_client), []
    start(owner)
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "test")
    owner.post("/app/audits/1/4/photo", files=picture)

    def read(**fields):
        result = reader.to_result(reading(**{"status": "found", **fields}))
        monkeypatch.setattr(reader, "read", lambda _: calls.append(1) or result)
        return owner.post("/app/audits/1/4/read")

    return owner, read, calls


@pytest.mark.parametrize("fields, state", [
    (dict(raw_text="30.02.26", use_by_date="2026-02-30"), None),
    (dict(raw_text="21.12.2026", use_by_date="21.12.2026"), None),
    (dict(raw_text="20.12.26 5 суток", made_date="2026-12-20", shelf_life_value=5, shelf_life_unit="days"), "soon"),
    (dict(raw_text="20.12.26 1 сутки", made_date="2026-12-20", shelf_life_value=1, shelf_life_unit="days"), "expired"),
    (dict(raw_text="25.12.26 5 суток", made_date="2026-12-25", shelf_life_value=5, shelf_life_unit="days"), None),
], ids=["нет такого дня", "не тот формат", "считает код", "просрочено", "из будущего"])
def test_code_not_ai_decides_what_to_do_with_a_reading(at_date, fields, state):
    _, read, _ = at_date
    assert read(**fields).status_code == 200
    saved = one("SELECT state FROM expiry_reads")
    assert (saved and saved[0]) == state


def test_manual_date_after_failed_reading_finishes_the_item(at_date):
    owner, read, _ = at_date
    assert "Дату не разобрать" in read(status="unreadable", raw_text="").text
    owner.post("/app/audits/1/4/expiry", data={"use_by": "2027-01-20"})
    assert one("SELECT answer FROM audit_items WHERE pos=4")[0] == "yes"


@pytest.mark.parametrize("key, calls_made", [("", 0), ("test", 1)])
def test_without_a_key_ai_is_never_called(at_date, monkeypatch, key, calls_made):
    owner, read, calls = at_date
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", key)
    read(status="no_date", raw_text="")
    assert len(calls) == calls_made


@pytest.mark.parametrize("limit", ["AI_DAILY_LIMIT", "AI_COMPANY_LIMIT"])
def test_ai_limit_opens_next_day(at_date, monkeypatch, picture, clock, limit):
    owner, read, calls = at_date
    monkeypatch.setattr(config, limit, 1)
    read(status="no_date", raw_text="")
    owner.post("/app/audits/1/4/photo", files=picture)
    assert "чтения закончились" in read(status="no_date", raw_text="").text and len(calls) == 1
    clock.set(2026, 12, 24, 9, 0)
    owner.post("/app/audits/1/4/photo", files=picture)
    read(status="no_date", raw_text="")
    assert len(calls) == 2


def test_company_limit_does_not_touch_the_neighbour(new_client, monkeypatch):
    monkeypatch.setattr(config, "AI_COMPANY_LIMIT", 1)
    new_client()
    write("INSERT INTO companies(name,created_at) VALUES('a','x'),('b','x')")
    con = db.connect()
    assert [service.ai_allowed(con, c) for c in (1, 1, 2)] == [True, False, True]
    con.close()


def together(*jobs):
    gate, results = threading.Barrier(len(jobs)), []

    def run(job):
        gate.wait()
        try:
            results.append(job())
        except Exception as error:  # noqa: BLE001 в тесте важен любой сбой
            results.append(repr(error))

    threads = [threading.Thread(target=run, args=(job,)) for job in jobs]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    return results


def twins(new_client, client, count):
    """Ещё телефоны того же человека."""
    others = [new_client() for _ in range(count)]
    [o.cookies.set("sid", client.cookies.get("sid")) for o in others]
    return others


def test_one_photo_is_read_once_even_from_two_phones(at_date, new_client, monkeypatch):
    owner, _, calls = at_date
    monkeypatch.setattr(reader, "read", lambda _: calls.append(1) or reader.Result("found", Label(use_by="2027-01-20")))
    phones = twins(new_client, owner, 4)
    codes = together(*[lambda p=p: p.post("/app/audits/1/4/read").status_code for p in phones])
    assert codes == [200] * 4 and len(calls) == 1 and one("SELECT COUNT(*) FROM expiry_reads")[0] == 1


def test_accept_from_two_phones(new_client, picture):
    owner = owner_of(new_client)
    audit(owner, no=(3,), send=True)
    shift = shift_of(new_client)
    codes = together(*[lambda s=s: s.post("/my/tasks/1", files=picture).status_code for s in twins(new_client, shift, 3)])
    assert codes == [200] * 3 and status() == "review"
    codes = together(*[lambda p=p: p.post("/app/tasks/1/accept").status_code for p in twins(new_client, owner, 4)])
    assert codes == [200] * 4 and status() == "closed"


def test_two_networks_add_same_street_at_once(new_client):
    a, b = owner_of(new_client), owner_of(new_client, "b@example.com")
    data = {"name": "Мира", "password": "smena-hleb-3"}
    codes = together(lambda: a.post("/app/points", data=data).status_code, lambda: b.post("/app/points", data=data).status_code)
    logins = [r["login"] for r in rows("SELECT login FROM point_list WHERE name='Мира'")]
    assert codes == [200, 200] and len(set(logins)) == 2


def test_photo_ceiling_holds_for_two_phones(new_client, monkeypatch):
    owner = owner_of(new_client)
    start(owner)
    for _ in range(9):
        owner.post("/app/audits/1/2/photo", files=upload(image()))
    both, real = threading.Barrier(2), photos._small

    def slow(data):
        image_ = real(data)
        try:
            both.wait(2)  # оба уже посчитали «девять», записать ещё никто не успел
        except threading.BrokenBarrierError:
            pass
        return image_

    monkeypatch.setattr(photos, "_small", slow)
    together(*[lambda p=p: p.post("/app/audits/1/2/photo", files=upload(image())).status_code
               for p in twins(new_client, owner, 2)])
    assert one("SELECT COUNT(*) FROM photos")[0] == 10


def test_accept_does_not_override_a_return(new_client, picture):
    owner = owner_of(new_client)
    audit(owner, no=(3,), send=True)
    shift_of(new_client).post("/my/tasks/1", files=picture)
    con = db.connect()
    seen_before = con.execute("SELECT * FROM task_list WHERE id=1").fetchone()  # так читает обработчик «Принять»
    owner.post("/app/tasks/1/reopen", data={"comment": "переделать"})
    try:
        service.accept_task(con, seen_before)
        con.commit()
    except ValueError:
        pass
    finally:
        con.close()
    assert status() == "open"


# База, какой её создаёт версия на сервере (c22b95c). Не обновлять вслед за кодом: в этом смысл теста.
SERVER_SCHEMA = """
CREATE TABLE companies(id INTEGER PRIMARY KEY, name TEXT NOT NULL, is_demo INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
CREATE TABLE users(id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  name TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('checker','staff')), email TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE sessions(token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, expires_at TEXT NOT NULL);
CREATE TABLE points(id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  name TEXT NOT NULL, user_id INTEGER REFERENCES users(id) ON DELETE SET NULL, tz TEXT NOT NULL DEFAULT 'Europe/Moscow');
CREATE TABLE templates(id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  name TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'draft', created_at TEXT NOT NULL);
CREATE TABLE template_items(id INTEGER PRIMARY KEY, template_id INTEGER NOT NULL REFERENCES templates(id) ON DELETE CASCADE,
  pos INTEGER NOT NULL, section TEXT NOT NULL, question TEXT NOT NULL, points INTEGER NOT NULL,
  need_photo INTEGER NOT NULL, critical INTEGER NOT NULL, kind TEXT NOT NULL DEFAULT 'plain', task_title TEXT NOT NULL);
CREATE TABLE audits(id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  point_id INTEGER NOT NULL REFERENCES points(id) ON DELETE CASCADE, template_name TEXT NOT NULL,
  started_at TEXT NOT NULL, finished_at TEXT, sent_at TEXT, score INTEGER, critical_failed INTEGER NOT NULL DEFAULT 0,
  report_token TEXT NOT NULL UNIQUE);
CREATE TABLE audit_items(id INTEGER PRIMARY KEY, audit_id INTEGER NOT NULL REFERENCES audits(id) ON DELETE CASCADE,
  pos INTEGER NOT NULL, section TEXT NOT NULL, question TEXT NOT NULL, points INTEGER NOT NULL,
  need_photo INTEGER NOT NULL, critical INTEGER NOT NULL, kind TEXT NOT NULL, task_title TEXT NOT NULL,
  answer TEXT, comment TEXT NOT NULL DEFAULT '', due_at TEXT, UNIQUE(audit_id, pos));
CREATE TABLE tasks(id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  audit_item_id INTEGER NOT NULL UNIQUE REFERENCES audit_items(id) ON DELETE CASCADE,
  point_id INTEGER NOT NULL REFERENCES points(id) ON DELETE CASCADE, title TEXT NOT NULL,
  details TEXT NOT NULL DEFAULT '', due_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
  return_comment TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, closed_at TEXT,
  photos_before_return INTEGER NOT NULL DEFAULT 0);
CREATE TABLE photos(id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  filename TEXT NOT NULL UNIQUE, audit_item_id INTEGER REFERENCES audit_items(id) ON DELETE CASCADE,
  task_id INTEGER REFERENCES tasks(id) ON DELETE CASCADE, created_at TEXT NOT NULL);
CREATE TABLE expiry_reads(id INTEGER PRIMARY KEY, audit_item_id INTEGER NOT NULL REFERENCES audit_items(id) ON DELETE CASCADE,
  photo_id INTEGER REFERENCES photos(id) ON DELETE SET NULL, product TEXT NOT NULL, source TEXT NOT NULL,
  use_by TEXT NOT NULL, state TEXT NOT NULL, verdict TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE ai_reads(id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  photo_id INTEGER NOT NULL UNIQUE REFERENCES photos(id) ON DELETE CASCADE, model TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'started', why TEXT NOT NULL DEFAULT '', raw_text TEXT NOT NULL DEFAULT '',
  product TEXT NOT NULL DEFAULT '', tokens_in INTEGER NOT NULL DEFAULT 0, tokens_out INTEGER NOT NULL DEFAULT 0,
  ms INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
CREATE TABLE ai_spent(day TEXT NOT NULL, company_id INTEGER NOT NULL, reads INTEGER NOT NULL, PRIMARY KEY(day, company_id));
CREATE TABLE events(id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  type TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(company_id, type));
CREATE VIEW point_list AS SELECT p.*, u.email AS login FROM points p;
"""


def test_server_database_still_works(new_client, tmp_path):
    """База с сервера (со старым представлением) открывается новым кодом, весь путь проходит."""
    con = sqlite3.connect(tmp_path / "app.db")
    con.executescript(SERVER_SCHEMA.replace("CREATE VIEW point_list AS SELECT p.*, u.email AS login FROM points p;",
                                            "CREATE VIEW point_list AS SELECT * FROM points;"))
    con.execute("INSERT INTO companies(name,created_at) VALUES('Старая сеть','2026-12-23')")
    con.commit()
    con.close()
    owner = new_client()
    register(owner, "new@example.com")
    point = one("SELECT id FROM points")[0]
    audit(owner, no=(3,), point=point, send=True)
    assert shift_of(new_client).get("/my/tasks/1").status_code == 200
    assert one("SELECT COUNT(*) FROM companies")[0] == 2


def test_restart_keeps_people_and_data(new_client):
    owner = owner_of(new_client)
    audit(owner, no=(3,))
    fresh = new_client()  # сервис запустился ещё раз на той же базе
    fresh.cookies.set("sid", owner.cookies.get("sid"))
    assert fresh.get("/app/audits/1/result").status_code == 200 and one("SELECT COUNT(*) FROM tasks")[0] == 1


def test_todays_copy_is_not_overwritten_and_half_copy_is_cleaned(new_client, clock, monkeypatch):
    monkeypatch.setattr(backup, "every_day", lambda stop: None)  # иначе сервис при запуске делает копию одновременно с тестом
    owner_of(new_client)
    folder = config.DATA_DIR / "backup"
    folder.mkdir(exist_ok=True)
    for old in folder.iterdir():
        old.unlink()
    (folder / "app-2026-12-23.part").write_bytes(b"obryvok")
    backup.make()
    first = (folder / "app-2026-12-23.db").read_bytes()
    write("DELETE FROM users")
    backup.make()
    assert (folder / "app-2026-12-23.db").read_bytes() == first and not list(folder.glob("*.part"))
