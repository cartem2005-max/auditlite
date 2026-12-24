"""Заполненная сеть для показа. Все названия, люди и баллы выдуманы."""
import hashlib
import logging
import threading
from datetime import datetime, time, timedelta, timezone

from . import config, service
from .catalog import BASE
from .db import connect, insert, utcnow

CHECKLIST_NAME = "Пекарня, обычная проверка"
CHECKLIST = [item.row() for item in BASE]
_FIRST_VERSION = "2719b5b6ef10"  # отпечаток прежнего набора из 11 вопросов

# точка, сколько дней назад проверяли, пункты с ответом «Нет» в каждой проверке
_POINTS = [
    ("Лесная, 4", (16, 2), (3, 9), (2, 7, 11)),
    ("Мира, 18", (9, 2), (2, 9, 17), (6, 11)),
    ("Вокзальная", (9, 2), (9, 12), (18,)),
    ("Садовая, 5", (9, 2), (9,), (16,)),
    ("Южный рынок", (9, 2), (15,), ()),
]
READY_CHECKER, READY_STAFF = "anna@pekarni.test", "lesnaya-4"


def ready_network() -> None:
    """Заполненная сеть: проверяющий и вход у каждой пекарни. Создаётся один раз при запуске, если в настройках есть READY_PASSWORD."""
    if not config.READY_PASSWORD:
        return
    con = connect()
    try:
        if not con.execute("SELECT 1 FROM users WHERE email=?", (READY_CHECKER,)).fetchone():
            _fill(con, config.READY_PASSWORD)
            con.commit()
    except service.ServiceError as error:  # из-за плохого пароля в настройках сервис не должен падать по кругу
        logging.getLogger("uvicorn.error").warning("Заполненная сеть не создана: %s", error)
    finally:
        con.close()


def keep_fresh() -> None:
    """Сеть для показа стоит неделями. Несрочные замечания из заполнения не должны через два дня просрочиться все разом.

    Опасное как было просроченным, так и остаётся. То, что люди сделали сами, не трогаем."""
    con = connect()
    try:
        for task in con.execute("SELECT t.id, t.due_at, p.tz FROM tasks t JOIN points p ON p.id=t.point_id JOIN companies c ON c.id=t.company_id "
                                "JOIN audit_items i ON i.id=t.audit_item_id JOIN audits a ON a.id=i.audit_id WHERE c.is_demo=1 AND t.status='open' "
                                "AND t.return_comment='' AND i.critical=0 AND a.started_at=a.finished_at").fetchall():
            now = service.local_now(task["tz"])
            if datetime.fromisoformat(task["due_at"]) < now + timedelta(hours=2):
                due = datetime.combine(now.date() + timedelta(days=1), time(20))
                con.execute("UPDATE tasks SET due_at=? WHERE id=?", (due.isoformat(timespec="minutes"), task["id"]))
        con.commit()
    finally:
        con.close()


def every_hour(stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            keep_fresh()
        except Exception as error:  # noqa: BLE001 сервис из-за этого вставать не должен
            logging.getLogger("uvicorn.error").warning("Сроки в сети для показа не сдвинулись: %s", error)
        stop.wait(3600)


def fingerprint(questions: list[str]) -> str:
    return hashlib.sha256("|".join(questions).encode()).hexdigest()[:12]


def refresh_checklists() -> None:
    """Сети, которые взяли прежний готовый чек-лист и не меняли его, получают новый. Старые проверки остаются как были."""
    con = connect()
    try:
        for template in con.execute("SELECT id FROM templates WHERE name=?", (CHECKLIST_NAME,)).fetchall():
            questions = [r["question"] for r in con.execute("SELECT question FROM template_items WHERE template_id=? ORDER BY pos", (template["id"],))]
            if fingerprint(questions) == _FIRST_VERSION:
                service.save_items(con, template["id"], CHECKLIST)
        con.commit()
    finally:
        con.close()


def _fill(con, password: str) -> None:
    company = insert(con, "companies", name="Наши пекарни", is_demo=1, created_at=utcnow())
    service.add_checker(con, company, "Анна", READY_CHECKER, password)
    template = service.create_template(con, company, CHECKLIST_NAME, CHECKLIST)
    for name, ages, *history in _POINTS:
        point = service.add_point(con, company, name, password)
        for days, failed in zip(ages, history):
            _past_audit(con, company, point, template, days, failed)


def _past_audit(con, company: int, point: int, template: int, days: int, failed: tuple[int, ...]) -> None:
    """Прошлая проверка считается теми же правилами, что и настоящая, только без фото."""
    audit_id = service.start_audit(con, company, point, template)
    for item in service.items(con, audit_id):
        bad = item["pos"] in failed
        con.execute("UPDATE audit_items SET answer=? WHERE id=?", ("no" if bad else "yes", item["id"]))
        if bad and item["kind"] == "expiry":
            insert(con, "expiry_reads", audit_item_id=item["id"], product="Сливки 33 %", source="person",
                   use_by=(datetime.now() - timedelta(days=days + 1)).strftime("%Y-%m-%dT23:59"), state="expired",
                   verdict="Просрочено на 1 день", created_at=utcnow())
    audit = con.execute("SELECT a.*, p.tz FROM audits a JOIN points p ON p.id=a.point_id WHERE a.id=?",
                        (audit_id,)).fetchone()
    service.complete(con, audit, service.local_now(audit["tz"]).replace(hour=12) - timedelta(days=days))
    when = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    con.execute("UPDATE audits SET started_at=?, finished_at=?, sent_at=? WHERE id=?", (when, when, when, audit_id))
    if days > 5:
        con.execute("UPDATE tasks SET status='closed', closed_at=? WHERE audit_item_id IN "
                    "(SELECT id FROM audit_items WHERE audit_id=?)", (when, audit_id))
