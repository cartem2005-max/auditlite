"""Сценарий целиком: шаблон, проверка, балл, задачи. Веб-слой сюда не заглядывает внутрь."""
import re
import secrets
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

from . import config, expiry, reader, scoring, security, task_rules
from .db import insert, lock, utcnow
from .expiry import Label

SOURCES = ("ai", "person")
CHECKER, STAFF = "checker", "staff"
LATIN = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
                 "a b v g d e e zh z i y k l m n o p r s t u f h c ch sh sch  y  e yu ya".split(" ")))


class ServiceError(ValueError):
    """Так сделать нельзя, текст показываем человеку."""


def token() -> str:
    return secrets.token_urlsafe(24)


def local_now(tz: str) -> datetime:
    return datetime.now(ZoneInfo(tz)).replace(tzinfo=None, microsecond=0)


def event(con: sqlite3.Connection, company_id: int, kind: str) -> None:
    """Шаг воронки. Пишется один раз на компанию: нам нужен первый."""
    con.execute("INSERT OR IGNORE INTO events(company_id,type,created_at) VALUES(?,?,?)", (company_id, kind, utcnow()))


# --- входы ---

def new_password(password: str) -> str:
    if len(password) < 8:
        raise ServiceError("Пароль от 8 знаков")
    if len(password) > 200:
        raise ServiceError("Пароль до 200 знаков")
    if security.weak_password(password):
        raise ServiceError("Такой пароль легко подобрать. Смешайте буквы и цифры")
    return password


def add_user(con, company_id: int, name: str, role: str, email: str, password: str) -> int:
    """Проверяющий входит под своей почтой, пекарня под логином, одним на всю смену."""
    if len(password) < 8:
        raise ServiceError("Пароль от 8 знаков")
    if security.like_login(password, email):
        raise ServiceError("Пароль повторяет логин, такой легко подобрать")
    lock(con)
    if con.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
        raise ServiceError("С этой почтой уже есть учётка, войдите в неё")
    return insert(con, "users", company_id=company_id, name=name, role=role, email=email,
                  password_hash=security.hash_password(password), created_at=utcnow())


def add_checker(con, company_id: int, name: str, email: str, password: str) -> int:
    email, name = email.strip().lower(), name.strip()[:80]
    if not name:
        raise ServiceError("Напишите имя")
    if len(email) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise ServiceError("Проверьте почту")
    return add_user(con, company_id, name, CHECKER, email, password)


def _latin(name: str) -> str:
    latin = "".join(LATIN.get(letter, letter) for letter in name.lower())
    return re.sub(r"[^a-z0-9]+", "-", latin).strip("-")[:24].strip("-")


def typed_login(text: str) -> str:
    """Вместо логина можно набрать название пекарни: «Лесная, 4» это lesnaya-4."""
    text = text.strip().lower()
    return text if "@" in text or re.fullmatch(r"[a-z0-9-]*", text) else _latin(text)


def make_login(con, name: str) -> str:
    """«Лесная, 4» превращается в lesnaya-4. Если логин занят, в конце добавляются цифры."""
    base = _latin(name) or "pekarnya"
    login, size = base, 2
    while con.execute("SELECT 1 FROM users WHERE email=?", (login,)).fetchone():
        login = f"{base}-{secrets.randbelow(9 * 10 ** size) + 10 ** size}"
        size += 1  # с каждым разом длиннее, поэтому свободный найдётся всегда
    return login


def add_point(con, company_id: int, name: str, password: str) -> int:
    name = name.strip()[:80]
    if not name:
        raise ServiceError("Напишите название или адрес")
    lock(con)
    if len(point_list(con, company_id)) >= config.POINTS_LIMIT:
        raise ServiceError(f"В одной сети до {config.POINTS_LIMIT} пекарен")
    if " ".join(name.lower().split()) in {" ".join(p["name"].lower().split()) for p in point_list(con, company_id)}:
        raise ServiceError("Такая пекарня у вас уже есть")
    account = add_user(con, company_id, name, STAFF, make_login(con, name), password)
    return insert(con, "points", company_id=company_id, name=name, user_id=account)


def set_point_password(con, point: sqlite3.Row, password: str) -> None:
    """Новый пароль сразу закрывает старые входы: уволенный сотрудник больше ничего не увидит."""
    if con.execute("SELECT is_demo FROM companies WHERE id=?", (point["company_id"],)).fetchone()[0]:
        raise ServiceError("В этой сети пароль общий, поменять его нельзя")  # иначе один гость закроет вход остальным
    if not point["user_id"]:
        account = add_user(con, point["company_id"], point["name"], STAFF, make_login(con, point["name"]), password)
        con.execute("UPDATE points SET user_id=? WHERE id=?", (account, point["id"]))
        return
    if security.like_login(password, point["login"]):
        raise ServiceError("Пароль повторяет логин, такой легко подобрать")
    con.execute("UPDATE users SET password_hash=? WHERE id=?", (security.hash_password(password), point["user_id"]))
    con.execute("DELETE FROM sessions WHERE user_id=?", (point["user_id"],))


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
        if not 1 <= item["points"] <= 50:
            raise ServiceError(f"Пункт {pos}: баллы от 1 до 50")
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
    if con.execute("SELECT COUNT(*) FROM audits WHERE company_id=? AND started_at>=?",
                   (company_id, utcnow()[:10])).fetchone()[0] >= config.AUDITS_PER_DAY:
        raise ServiceError("Сегодня проверок уже слишком много, продолжите завтра")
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


def default_due(con, item: sqlite3.Row, now: datetime) -> datetime:
    expired = con.execute("SELECT 1 FROM expiry_reads WHERE audit_item_id=? AND state='expired'", (item["id"],)).fetchone()
    return task_rules.due(now, expired_product=bool(expired), critical=bool(item["critical"]))


def set_task(con, item: sqlite3.Row, due_at: str, now: datetime) -> None:
    """К какому сроку: проверяющий может поменять то, что предложил сервис."""
    _editable(con, item)
    due = None
    if due_at:
        try:
            due = datetime.fromisoformat(due_at).replace(tzinfo=None, second=0, microsecond=0)
        except ValueError as error:
            raise ServiceError("Срок не похож на дату") from error
        if due <= now:
            raise ServiceError("Этот срок уже прошёл, поставьте другой")
    con.execute("UPDATE audit_items SET due_at=? WHERE id=?",
                (due.isoformat(timespec="minutes") if due else None, item["id"]))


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


def ai_allowed(con, company_id: int) -> bool:
    """Счётчик отдельно от фото и сетей: удаление сети не возвращает потраченное."""
    day = utcnow()[:10]
    total, own = con.execute("SELECT COALESCE(SUM(reads),0), COALESCE(SUM(CASE WHEN company_id=? THEN reads END),0) "
                             "FROM ai_spent WHERE day=?", (company_id, day)).fetchone()
    if total >= config.AI_DAILY_LIMIT or own >= config.AI_COMPANY_LIMIT:
        return False
    con.execute("INSERT INTO ai_spent VALUES(?,?,1) ON CONFLICT(day, company_id) DO UPDATE SET reads=reads+1", (day, company_id))
    return True


def read_photo(con, company_id: int, item: sqlite3.Row, photo: sqlite3.Row, tz: str) -> None:
    """Одно фото читаем один раз. Пока ИИ думает, база свободна: попытка записана до вызова."""
    _editable(con, item)
    if item["kind"] != "expiry":
        raise ServiceError("Для этого пункта срок не нужен")
    con.execute("BEGIN IMMEDIATE")
    if con.execute("INSERT OR IGNORE INTO ai_reads(company_id,photo_id,model,created_at) VALUES(?,?,?,?)",
                   (company_id, photo["id"], config.AI_MODEL, utcnow())).rowcount == 0:
        con.rollback()
        return
    allowed = ai_allowed(con, company_id)
    if not allowed:
        con.execute("UPDATE ai_reads SET status='limit', why='На сегодня чтения закончились. Введите дату сами' WHERE photo_id=?", (photo["id"],))
    con.commit()
    if not allowed:
        return
    try:
        got = reader.read((config.DATA_DIR / "photos" / photo["filename"]).read_bytes())
    except FileNotFoundError:
        return
    lock(con)
    if not con.execute("SELECT 1 FROM photos WHERE id=?", (photo["id"],)).fetchone():
        return  # пока ИИ читал, фото удалили
    status, why = got.status, got.why
    if got.label:
        try:
            add_expiry(con, item, tz, got.product, got.label, "ai", photo["id"])
        except ServiceError as error:
            status, why = "check", str(error)
    con.execute("UPDATE ai_reads SET status=?, why=?, raw_text=?, product=?, tokens_in=?, tokens_out=?, ms=? WHERE photo_id=?",
                (status, why, got.raw, got.product, got.tokens_in, got.tokens_out, got.ms, photo["id"]))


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
    lock(con)
    audit = con.execute("SELECT a.*, p.tz FROM audits a JOIN points p ON p.id=a.point_id WHERE a.id=?",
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
               title=row["task_title"], details=details,
               due_at=row["due_at"] or due.isoformat(timespec="minutes"), created_at=utcnow())
        event(con, audit["company_id"], "first_task")


# --- задача ---

def send(con, audit: sqlite3.Row) -> None:
    """После отправки замечания появляются у пекарни. До этого их видит только проверяющий."""
    if not audit["finished_at"]:
        raise ServiceError("Сначала завершите проверку")
    if con.execute("SELECT 1 FROM task_list WHERE audit_id=? AND account_id IS NULL", (audit["id"],)).fetchone():
        raise ServiceError("У этой пекарни нет входа, замечания никто не увидит. Создайте его на странице пекарни")
    con.execute("UPDATE audits SET sent_at=COALESCE(sent_at,?) WHERE id=?", (utcnow(), audit["id"]))


def submit_task(con, task: sqlite3.Row) -> None:
    """Считаем только фото, снятые после последнего возврата: старое не подходит."""
    total = con.execute("SELECT COUNT(*) FROM photos WHERE task_id=?", (task["id"],)).fetchone()[0]
    status = task_rules.submit(task["status"], total - task["photos_before_return"])
    con.execute("UPDATE tasks SET status=? WHERE id=?", (status, task["id"]))


def accept_task(con, task: sqlite3.Row) -> None:
    con.execute("UPDATE tasks SET status=?, closed_at=? WHERE id=?", (task_rules.accept(task["status"]), utcnow(), task["id"]))
    event(con, task["company_id"], "first_closed_task")


def with_fixes(con, audit_id: int, accepted_only: bool = False) -> scoring.Result:
    """Каким будет балл, если исправленное засчитать. Балл самой проверки не меняется."""
    done = (task_rules.CLOSED,) if accepted_only else (task_rules.CLOSED, task_rules.REVIEW)
    fixed = {t["audit_item_id"] for t in con.execute("SELECT * FROM task_list WHERE audit_id=?", (audit_id,))
             if t["status"] in done}
    if not fixed:
        audit = con.execute("SELECT score, critical_failed FROM audits WHERE id=?", (audit_id,)).fetchone()
        return scoring.Result(audit["score"], 100 - (audit["score"] or 0), bool(audit["critical_failed"]))
    return scoring.calculate([scoring.Item(r["points"], scoring.YES if r["id"] in fixed else r["answer"], bool(r["critical"]))
                              for r in items(con, audit_id)])


def reopen_task(con, task: sqlite3.Row, comment: str, now: datetime) -> None:
    status = task_rules.reopen(task["status"], comment)
    old = con.execute("SELECT COUNT(*) FROM photos WHERE task_id=?", (task["id"],)).fetchone()[0]
    due = task_rules.due(now, expired_product=False, critical=True)
    con.execute("UPDATE tasks SET status=?, closed_at=NULL, photos_before_return=?, return_comment=?, due_at=? WHERE id=?",
                (status, old, comment.strip()[:500], due.isoformat(timespec="minutes"), task["id"]))


# --- сводка ---

def point_list(con, company_id: int) -> list[sqlite3.Row]:
    return con.execute("SELECT * FROM point_list WHERE company_id=? ORDER BY id", (company_id,)).fetchall()


def summary(con, company_id: int) -> list[dict]:
    points = []
    for p in point_list(con, company_id):
        last = con.execute("SELECT * FROM audits WHERE point_id=? AND finished_at IS NOT NULL ORDER BY finished_at DESC, id DESC LIMIT 2",
                           (p["id"],)).fetchall()
        now = local_now(p["tz"])
        dues = [datetime.fromisoformat(t["due_at"]) for t in
                con.execute("SELECT due_at FROM tasks WHERE point_id=? AND status='open'", (p["id"],))]
        waiting = con.execute("SELECT COUNT(*) FROM tasks WHERE point_id=? AND status='review'", (p["id"],)).fetchone()[0]
        found = last[0]["score"] if last else None
        before = last[1]["score"] if len(last) > 1 else None
        # на главном экране пекарня такая, какая она сейчас: принятые исправления уже засчитаны
        now_is = with_fixes(con, last[0]["id"], accepted_only=True) if last else None
        score, critical = (now_is.score, now_is.critical_failed) if now_is else (None, False)
        points.append({
            "id": p["id"], "name": p["name"], "score": score,
            "was": found if found != score else None,
            "delta": found - before if found is not None and before is not None else None,
            "open": len(dues), "waiting": waiting, "overdue": sum(d < now for d in dues), "critical": critical,
            "level": scoring.level(score, critical), "audited": last[0]["finished_at"] if last else None})
    order = {"bad": 0, "mid": 1, "none": 2, "good": 3}
    return sorted(points, key=lambda p: (order[p["level"]], p["score"] if p["score"] is not None else 101))


def oldest(points: list[dict]) -> dict | None:
    """Кого проверять следующим: кого не проверяли дольше всех."""
    return min(points, key=lambda p: p["audited"] or "", default=None)


def in_work(con, company_id: int, account_id: int | None = None) -> list[dict]:
    """Проверки с замечаниями, свежие сверху. С account_id только отправленное этой пекарне."""
    rows = con.execute(
        "SELECT a.*, p.name, COUNT(*) AS total, SUM(t.status='open') AS open, SUM(t.status='review') AS review, "
        "SUM(t.status='open' AND t.return_comment<>'') AS returned FROM task_list t JOIN audits a ON a.id=t.audit_id "
        "JOIN points p ON p.id=a.point_id WHERE a.company_id=? AND (? IS NULL OR (p.user_id=? AND a.sent_at IS NOT NULL)) "
        "GROUP BY a.id ORDER BY a.finished_at DESC, a.id DESC", (company_id, account_id, account_id))
    return [dict(r) for r in rows]
