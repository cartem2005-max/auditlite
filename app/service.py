"""Сценарий целиком: шаблон, проверка, балл, задачи. Веб-слой сюда не заглядывает внутрь."""
import secrets
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

from . import expiry, scoring, task_rules
from .db import insert, utcnow
from .expiry import Label

SOURCES = ("ai", "person")


class ServiceError(ValueError):
    """Так сделать нельзя, текст показываем человеку."""


def token() -> str:
    return secrets.token_urlsafe(24)


def local_now(tz: str) -> datetime:
    return datetime.now(ZoneInfo(tz)).replace(tzinfo=None, microsecond=0)


def event(con: sqlite3.Connection, company_id: int, kind: str) -> None:
    """Шаг воронки. Пишется один раз на компанию: нам нужен первый."""
    con.execute("INSERT OR IGNORE INTO events(company_id,type,created_at) VALUES(?,?,?)", (company_id, kind, utcnow()))


# --- шаблон ---

def create_template(con, company_id: int, name: str, items: list[dict], status: str = "ready") -> int:
    if not items:
        raise ServiceError("В чек-листе нет ни одного пункта")
    template_id = insert(con, "templates", company_id=company_id, name=name, status=status, created_at=utcnow())
    save_items(con, template_id, items)
    if status == "ready":
        event(con, company_id, "first_template")
    return template_id


def save_items(con, template_id: int, items: list[dict]) -> None:
    con.execute("DELETE FROM template_items WHERE template_id=?", (template_id,))
    for pos, item in enumerate(items, 1):
        if not item["question"].strip():
            raise ServiceError(f"Пункт {pos}: напишите вопрос")
        if not 1 <= item["points"] <= 20:
            raise ServiceError(f"Пункт {pos}: баллы от 1 до 20")
        insert(con, "template_items", template_id=template_id, pos=pos, section=item["section"].strip(),
               question=item["question"].strip(), points=item["points"], need_photo=int(item["need_photo"]),
               critical=int(item["critical"]), kind=item["kind"], task_title=item["task_title"].strip() or item["question"].strip())


# --- проверка ---

def start_audit(con, company_id: int, point_id: int, template_id: int) -> int:
    """Вопросы копируются в проверку: правка шаблона не меняет старые отчёты."""
    template = con.execute("SELECT * FROM templates WHERE id=? AND company_id=? AND status='ready'",
                           (template_id, company_id)).fetchone()
    point = con.execute("SELECT id FROM points WHERE id=? AND company_id=?", (point_id, company_id)).fetchone()
    if not template or not point:
        raise ServiceError("Нет такой точки или чек-листа")
    audit_id = insert(con, "audits", company_id=company_id, point_id=point_id, template_name=template["name"],
                      started_at=utcnow(), report_token=token())
    con.execute(
        "INSERT INTO audit_items(audit_id,pos,section,question,points,need_photo,critical,kind,task_title) "
        "SELECT ?,pos,section,question,points,need_photo,critical,kind,task_title FROM template_items "
        "WHERE template_id=? ORDER BY pos", (audit_id, template_id))
    return audit_id


def items(con, audit_id: int) -> list[sqlite3.Row]:
    return con.execute(
        "SELECT i.*, (SELECT COUNT(*) FROM photos p WHERE p.audit_item_id=i.id) AS photos FROM audit_items i "
        "WHERE audit_id=? ORDER BY pos", (audit_id,)).fetchall()


def for_scoring(rows: list[sqlite3.Row]) -> list[scoring.Item]:
    return [scoring.Item(r["points"], r["answer"], bool(r["critical"]), bool(r["need_photo"]), r["photos"] > 0)
            for r in rows]


def _editable(con, item: sqlite3.Row) -> None:
    done = con.execute("SELECT finished_at FROM audits WHERE id=?", (item["audit_id"],)).fetchone()["finished_at"]
    if done:
        raise ServiceError("Проверка уже завершена")


def set_answer(con, item: sqlite3.Row, answer: str, comment: str) -> None:
    _editable(con, item)
    if answer not in scoring.ANSWERS:
        raise ServiceError("Выберите ответ")
    expired = con.execute("SELECT 1 FROM expiry_reads WHERE audit_item_id=? AND state='expired'", (item["id"],)).fetchone()
    if expired and answer != scoring.NO:
        raise ServiceError("Здесь найдена просрочка. Удалите ошибочную дату или ответьте «Нет»")
    con.execute("UPDATE audit_items SET answer=?, comment=? WHERE id=?", (answer, comment.strip()[:1000], item["id"]))


def add_expiry(con, item: sqlite3.Row, tz: str, product: str, label: Label, source: str,
               photo_id: int | None) -> expiry.Verdict:
    """Ответ пункта ставит код: есть хоть одна просрочка, значит «Нет»."""
    _editable(con, item)
    if item["kind"] != "expiry" or source not in SOURCES:
        raise ServiceError("Для этого пункта срок не нужен")
    verdict = expiry.judge(label, local_now(tz))
    if verdict.state == expiry.ASK:
        raise ServiceError(verdict.why)
    insert(con, "expiry_reads", audit_item_id=item["id"], photo_id=photo_id, product=product.strip()[:80] or "Продукт",
           source=source, use_by=verdict.until.isoformat(timespec="minutes"), state=verdict.state,
           verdict=verdict.text, created_at=utcnow())
    _recount(con, item["id"])
    return verdict


def remove_expiry(con, item: sqlite3.Row, read_id: int) -> None:
    _editable(con, item)
    con.execute("DELETE FROM expiry_reads WHERE id=? AND audit_item_id=?", (read_id, item["id"]))
    _recount(con, item["id"])


def _recount(con, item_id: int) -> None:
    states = [r["state"] for r in con.execute("SELECT state FROM expiry_reads WHERE audit_item_id=?", (item_id,))]
    answer = None if not states else scoring.NO if expiry.EXPIRED in states else scoring.YES
    con.execute("UPDATE audit_items SET answer=? WHERE id=?", (answer, item_id))


def finish_audit(con, audit_id: int) -> None:
    """Повторное нажатие ничего не меняет: ни балл, ни задачи."""
    audit = con.execute("SELECT a.*, p.tz, p.responsible FROM audits a JOIN points p ON p.id=a.point_id WHERE a.id=?",
                        (audit_id,)).fetchone()
    if audit["finished_at"]:
        return
    left = scoring.problems(for_scoring(items(con, audit_id)))
    if left:
        raise ServiceError("Не закончено: " + ", ".join(f"пункт {n + 1} ({why})" for n, why in left))
    complete(con, audit, local_now(audit["tz"]))


def complete(con, audit: sqlite3.Row, now: datetime) -> None:
    audit_id, rows = audit["id"], items(con, audit["id"])
    result = scoring.calculate(for_scoring(rows))
    con.execute("UPDATE audits SET finished_at=?, score=?, critical_failed=? WHERE id=?",
                (utcnow(), result.score, int(result.critical_failed), audit_id))
    event(con, audit["company_id"], "first_audit")
    for row in rows:
        if row["answer"] != scoring.NO:
            continue
        expired = con.execute("SELECT product, verdict FROM expiry_reads WHERE audit_item_id=? AND state='expired'",
                              (row["id"],)).fetchall()
        details = "; ".join(f"{e['product']}: {e['verdict'].lower()}" for e in expired) or row["comment"]
        due = task_rules.due(now, expired_product=bool(expired), critical=bool(row["critical"]))
        insert(con, "tasks", company_id=audit["company_id"], audit_item_id=row["id"], point_id=audit["point_id"],
               title=row["task_title"], details=details, responsible=audit["responsible"],
               due_at=due.isoformat(timespec="minutes"), token=token(), created_at=utcnow())
        event(con, audit["company_id"], "first_task")


# --- задача ---

def close_task(con, task: sqlite3.Row) -> None:
    """Считаем только фото, снятые после последнего возврата: старое не подходит."""
    total = con.execute("SELECT COUNT(*) FROM photos WHERE task_id=?", (task["id"],)).fetchone()[0]
    status = task_rules.close(task["status"], total - task["photos_before_return"])
    con.execute("UPDATE tasks SET status=?, closed_at=? WHERE id=?", (status, utcnow(), task["id"]))
    event(con, task["company_id"], "first_closed_task")


def reopen_task(con, task: sqlite3.Row, comment: str, now: datetime) -> None:
    status = task_rules.reopen(task["status"], comment)
    old = con.execute("SELECT COUNT(*) FROM photos WHERE task_id=?", (task["id"],)).fetchone()[0]
    due = task_rules.due(now, expired_product=False, critical=True)
    con.execute("UPDATE tasks SET status=?, closed_at=NULL, photos_before_return=?, return_comment=?, due_at=? WHERE id=?",
                (status, old, comment.strip()[:500], due.isoformat(timespec="minutes"), task["id"]))


# --- сводка ---

def summary(con, company_id: int) -> list[dict]:
    points = []
    for p in con.execute("SELECT * FROM points WHERE company_id=? ORDER BY id", (company_id,)):
        last = con.execute("SELECT * FROM audits WHERE point_id=? AND finished_at IS NOT NULL ORDER BY finished_at DESC, id DESC LIMIT 2",
                           (p["id"],)).fetchall()
        now = local_now(p["tz"])
        dues = [datetime.fromisoformat(t["due_at"]) for t in
                con.execute("SELECT due_at FROM tasks WHERE point_id=? AND status='open'", (p["id"],))]
        score = last[0]["score"] if last else None
        before = last[1]["score"] if len(last) > 1 else None
        critical = bool(last and last[0]["critical_failed"])
        points.append({
            "id": p["id"], "name": p["name"], "responsible": p["responsible"], "score": score,
            "delta": score - before if score is not None and before is not None else None,
            "open": len(dues), "overdue": sum(d < now for d in dues), "critical": critical,
            "level": scoring.level(score, critical), "audited": last[0]["finished_at"] if last else None})
    order = {"bad": 0, "mid": 1, "none": 2, "good": 3}
    return sorted(points, key=lambda p: (order[p["level"]], p["score"] if p["score"] is not None else 101))
