"""Общее для тестов: замороженные часы, быстрые пароли, короткий путь до готовой проверки. Тестов здесь нет."""
import io
from datetime import datetime, timezone

import pytest
from PIL import Image

from app import backup, config, db, photos, reader, security, service, telegram
from test_flow import one, register, rows, write


@pytest.fixture(autouse=True)
def quick_disk(monkeypatch):
    """Тестовой базе незачем ждать диска. Одно лишнее открытое соединение не даёт SQLite сворачивать журнал после каждого запроса."""
    real, held = db.connect, []

    def connect():
        con = real()
        con.execute("PRAGMA synchronous=OFF")
        if not held and (config.DATA_DIR / "app.db-wal").exists():
            held.append(real())
            held[0].execute("SELECT COUNT(*) FROM sqlite_master").fetchall()
        return con

    monkeypatch.setattr(db, "connect", connect)
    yield
    for con in held:
        con.close()


@pytest.fixture(autouse=True)
def quick_passwords(monkeypatch):
    """Настоящий scrypt делает каждую регистрацию долгой, а здесь проверяется не стойкость пароля."""
    real = security.hashlib.scrypt
    monkeypatch.setattr(security.hashlib, "scrypt", lambda data, **kw: real(data, **{**kw, "n": 2 ** 4}))


class Clock:
    def __init__(self, monkeypatch):
        self.utc = datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc)  # 12:00 в Москве
        clock = self

        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                return clock.utc.astimezone(tz) if tz else clock.utc.replace(tzinfo=None)

        monkeypatch.setattr(service, "datetime", Frozen)
        for module in (service, photos, backup, db, telegram):
            monkeypatch.setattr(module, "utcnow", lambda: clock.utc.isoformat(timespec="seconds"))

        class FrozenDay(reader.Day):
            @classmethod
            def today(cls):
                return clock.utc.date()

        monkeypatch.setattr(reader, "Day", FrozenDay)

    def set(self, *parts):
        self.utc = datetime(*parts, tzinfo=timezone.utc)


@pytest.fixture
def clock(monkeypatch):
    return Clock(monkeypatch)


def image(fmt="JPEG", size=(60, 40), mode="RGB", **save) -> bytes:
    buffer = io.BytesIO()
    Image.new(mode, size, "white").save(buffer, fmt, **save)
    return buffer.getvalue()


def upload(data: bytes, name="a.jpg"):
    return {"photo": (name, data, "image/jpeg")}


def start(client, point=1, template=1) -> int:
    page = client.post("/app/audits", data={"point_id": point, "template_id": template})
    return int(page.url.path.split("/")[-2])


def fill(audit_id: int, no=(), na=()):
    """Ответы прямо в базу: двадцать нажатий на каждую проверку только тянут время."""
    con = db.connect()
    company = con.execute("SELECT company_id FROM audits WHERE id=?", (audit_id,)).fetchone()[0]
    for item in con.execute("SELECT id, pos, need_photo FROM audit_items WHERE audit_id=?", (audit_id,)).fetchall():
        answer = "no" if item["pos"] in no else "na" if item["pos"] in na else "yes"
        con.execute("UPDATE audit_items SET answer=? WHERE id=?", (answer, item["id"]))
        shot = con.execute("SELECT 1 FROM photos WHERE audit_item_id=?", (item["id"],)).fetchone()
        if item["need_photo"] and answer != "na" and not shot:
            db.insert(con, "photos", company_id=company, filename=f"net-fajla-{item['id']}.jpg", audit_item_id=item["id"],
                      created_at="2000-01-01")
    con.commit()
    con.close()


def audit(client, no=(), na=(), point=1, send=False, template=1) -> int:
    audit_id = start(client, point, template)
    fill(audit_id, no, na)
    assert client.post(f"/app/audits/{audit_id}/finish").url.path.endswith("/result")
    if send:
        client.post(f"/app/audits/{audit_id}/send")
    return audit_id


def without_score(client, point=1) -> int:
    """До 25.12 проверку из одних «Здесь этого нет» можно было завершить. В базе такие остались, страницы обязаны их показывать."""
    audit_id = audit(client, point=point)
    write("UPDATE audit_items SET answer='na' WHERE audit_id=?", audit_id)
    write("UPDATE audits SET score=NULL WHERE id=?", audit_id)
    return audit_id


def shift_of(new_client, login="lesnaya", password="smena-hleb-3"):
    shift = new_client()
    assert shift.post("/login", data={"email": login, "password": password}).url.path == "/my"
    return shift


def owner_of(new_client, email="a@example.com", point="Лесная"):
    client = new_client()
    register(client, email, point)
    return client


def status(task_id=1) -> str:
    return one("SELECT status FROM tasks WHERE id=?", task_id)[0]


def main_screen():
    con = db.connect()
    try:
        return service.summary(con, 1)[0]
    finally:
        con.close()
