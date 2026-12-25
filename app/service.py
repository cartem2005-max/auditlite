"""Сценарий целиком: шаблон, проверка, балл, задачи. Веб-слой сюда не заглядывает внутрь."""
import re
import secrets
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import config, expiry, reader, scoring, security, task_rules
from .db import day_ago, insert, lock, utcnow, young
from .expiry import Label

SOURCES = ("ai", "person")
BAD = "state IN (%s)" % ",".join(f"'{state}'" for state in expiry.BAD)  # просрочено или без срока
CHECKER, STAFF = "checker", "staff"
LATIN = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
                 "a b v g d e e zh z i y k l m n o p r s t u f h c ch sh sch  y  e yu ya".split(" ")))


class ServiceError(ValueError):
    """Так сделать нельзя, текст показываем человеку."""


class BadDue(ServiceError):
    """Не подошёл только срок задачи. Остальное человек набрал не зря."""


class Gone(ServiceError):
    """Проверку удалили с другого телефона."""


class WrongPassword(ServiceError):
    """Не подошёл старый пароль. Такие попытки считаем, как на входе."""


def token() -> str:
    return secrets.token_urlsafe(24)


def local_now(tz: str) -> datetime:
    return datetime.now(ZoneInfo(tz)).replace(tzinfo=None, microsecond=0)


def event(con: sqlite3.Connection, company_id: int, kind: str) -> None:
    """Шаг воронки. Пишется один раз на компанию: нам нужен первый."""
    con.execute("INSERT OR IGNORE INTO events(company_id,type,created_at) VALUES(?,?,?)", (company_id, kind, utcnow()))


# --- входы ---

def new_password(password: str) -> str:
    password = password.strip()  # пробел в конце телефон ставит сам, человек его не видит
    if len(password) < 8:
        raise ServiceError("Пароль от 8 знаков")
    if len(password) > 200:
        raise ServiceError("Пароль до 200 знаков")
    if security.weak_password(password):
        raise ServiceError("Такой пароль легко подобрать. Смешайте буквы и цифры")
    return password


def add_user(con, company_id: int, name: str, role: str, email: str, password: str, secret: str = "") -> int:
    """Проверяющий входит под своей почтой, пекарня под логином, одним на всю смену."""
    if len(password) < 8:
        raise ServiceError("Пароль от 8 знаков")
    if security.like_login(password, email) or security.like_login(_latin(password), email):
        raise ServiceError("Пароль похож на логин, его легко угадать. Придумайте другой")
    secret = secret or security.hash_password(password)  # считается долго, поэтому до записи: базу в это время ждут другие
    lock(con)
    if con.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
        raise ServiceError("С этой почтой уже есть учётка, войдите в неё")
    return insert(con, "users", company_id=company_id, name=name, role=role, email=email, password_hash=secret, created_at=utcnow())


def add_checker(con, company_id: int, name: str, email: str, password: str, secret: str = "") -> int:
    email, name = email.strip().lower(), name.strip()[:80]
    if not name:
        raise ServiceError("Напишите имя")
    if len(email) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise ServiceError("Проверьте почту")
    return add_user(con, company_id, name, CHECKER, email, password, secret)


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


def _free_name(con, company_id: int, name: str, but: int = 0) -> str:
    name = " ".join(name.split())[:80]
    if not name:
        raise ServiceError("Напишите название или адрес")
    if name.lower() in {" ".join(p["name"].lower().split()) for p in point_list(con, company_id) if p["id"] != but}:
        raise ServiceError("Такая пекарня у вас уже есть")
    return name


def rename_point(con, point: sqlite3.Row, name: str) -> None:
    """Логин остаётся прежним: сотрудники его уже знают."""
    if con.execute("SELECT is_demo FROM companies WHERE id=?", (point["company_id"],)).fetchone()[0]:
        raise ServiceError("В этой сети названия общие, поменять их нельзя")
    lock(con)
    name = _free_name(con, point["company_id"], name, point["id"])
    con.execute("UPDATE points SET name=? WHERE id=?", (name, point["id"]))
    con.execute("UPDATE users SET name=? WHERE id=?", (name, point["user_id"]))


def known_tz(name: str) -> str:
    """Пояс присылает браузер проверяющего. Непонятный заменяем московским."""
    try:
        return ZoneInfo(name).key
    except (ValueError, OSError, KeyError):
        return "Europe/Moscow"


def add_point(con, company_id: int, name: str, password: str, tz: str = "") -> int:
    secret = security.hash_password(password)  # считается долго, поэтому до того, как занять базу
    lock(con)
    name = _free_name(con, company_id, name)
    if len(point_list(con, company_id)) >= config.POINTS_LIMIT:
        raise ServiceError(f"В одной сети до {config.POINTS_LIMIT} пекарен")
    account = add_user(con, company_id, name, STAFF, make_login(con, name), password, secret)
    return insert(con, "points", company_id=company_id, name=name, user_id=account, tz=known_tz(tz))


def close_all(con, user_id: int) -> None:
    """Закрыть все входы. Подключённые Telegram тоже: бывший сотрудник задач больше не получит."""
    con.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
    con.execute("DELETE FROM telegrams WHERE user_id=?", (user_id,))


def set_own_password(con, user_id: int, current: str, password: str) -> None:
    """Старый пароль спрашиваем, чтобы с чужого открытого телефона вход не увели. Все прежние входы закрываются."""
    user = con.execute("SELECT u.*, c.is_demo FROM users u JOIN companies c ON c.id=u.company_id WHERE u.id=?", (user_id,)).fetchone()
    if user["is_demo"]:
        raise ServiceError("В этой сети пароль общий, поменять его нельзя")
    if not security.check_password(current, user["password_hash"]) and not security.check_password(current.strip(), user["password_hash"]):
        raise WrongPassword("Текущий пароль не подходит")
    password = new_password(password)
    if password == current.strip():
        raise ServiceError("Это тот же пароль, придумайте другой")
    if security.like_login(password, user["email"]) or security.like_login(_latin(password), user["email"]):
        raise ServiceError("Пароль повторяет почту, такой легко подобрать")
    con.execute("UPDATE users SET password_hash=? WHERE id=?", (security.hash_password(password), user_id))
    close_all(con, user_id)


def set_point_password(con, point: sqlite3.Row, password: str) -> None:
    """Новый пароль сразу закрывает старые входы: уволенный сотрудник больше ничего не увидит."""
    if con.execute("SELECT is_demo FROM companies WHERE id=?", (point["company_id"],)).fetchone()[0]:
        raise ServiceError("В этой сети пароль общий, поменять его нельзя")  # иначе один гость закроет вход остальным
    if not point["user_id"]:
        account = add_user(con, point["company_id"], point["name"], STAFF, make_login(con, point["name"]), password)
        con.execute("UPDATE points SET user_id=? WHERE id=?", (account, point["id"]))
        return
    if security.like_login(password, point["login"]) or security.like_login(_latin(password), point["login"]):
        raise ServiceError("Пароль похож на логин, его легко угадать. Придумайте другой")
    con.execute("UPDATE users SET password_hash=? WHERE id=?", (security.hash_password(password), point["user_id"]))
    close_all(con, point["user_id"])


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
            raise ServiceError(f"Пункт {pos}: напишите, что проверить")
        if not 1 <= item["points"] <= 50:
            raise ServiceError(f"Пункт {pos}: баллы от 1 до 50")
        insert(con, "template_items", template_id=template_id, pos=pos, key=item.get("key", ""), section=item["section"].strip(),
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


def unfinished(con, company_id: int, point_id: int | None = None) -> dict | None:
    """Начатая проверка: где остановились и сколько уже отвечено."""
    row = con.execute(
        "SELECT a.id, a.point_id, p.name, COUNT(*) AS total, SUM(i.answer IS NOT NULL) AS done, MIN(CASE WHEN i.answer IS NULL THEN i.pos END) AS pos "
        "FROM audits a JOIN points p ON p.id=a.point_id JOIN audit_items i ON i.audit_id=a.id WHERE a.company_id=? AND a.finished_at IS NULL "
        "AND (? IS NULL OR a.point_id=?) GROUP BY a.id ORDER BY a.id DESC LIMIT 1", (company_id, point_id, point_id)).fetchone()
    return dict(row) if row else None


def drop_audit(con, audit: sqlite3.Row) -> list[str]:
    """Начали случайно. Удалить можно только незаконченную: по законченной уже есть отчёт и задачи."""
    if _finished(con, audit["id"]):
        raise ServiceError("Проверка уже завершена, удалить её нельзя")
    files = [r["filename"] for r in con.execute(
        "SELECT p.filename FROM photos p JOIN audit_items i ON i.id=p.audit_item_id WHERE i.audit_id=?", (audit["id"],))]
    con.execute("DELETE FROM audits WHERE id=?", (audit["id"],))
    return files


def items(con, audit_id: int) -> list[sqlite3.Row]:
    return con.execute(
        "SELECT i.*, (SELECT COUNT(*) FROM photos p WHERE p.audit_item_id=i.id) AS photos, "
        "EXISTS(SELECT 1 FROM expiry_reads r WHERE r.audit_item_id=i.id) AND EXISTS(SELECT 1 FROM photos p WHERE p.audit_item_id=i.id "
        "AND NOT EXISTS(SELECT 1 FROM expiry_reads r WHERE r.photo_id=p.id)) AS undated FROM audit_items i "
        "WHERE audit_id=? ORDER BY pos", (audit_id,)).fetchall()


def for_scoring(rows: list[sqlite3.Row]) -> list[scoring.Item]:
    return [scoring.Item(r["points"], r["answer"], bool(r["critical"]), bool(r["need_photo"]), r["photos"] > 0, bool(r["undated"]))
            for r in rows]


def _finished(con, audit_id: int) -> bool:
    lock(con)  # ответ и «Завершить» в одну секунду: второй подождёт первого
    audit = con.execute("SELECT finished_at FROM audits WHERE id=?", (audit_id,)).fetchone()
    if not audit:
        raise Gone("Эту проверку уже удалили")
    return bool(audit["finished_at"])


def _editable(con, item: sqlite3.Row) -> None:
    if _finished(con, item["audit_id"]):
        raise ServiceError("Проверка уже завершена")


def default_due(con, item: sqlite3.Row, now: datetime) -> datetime:
    bad = con.execute(f"SELECT 1 FROM expiry_reads WHERE audit_item_id=? AND {BAD}", (item["id"],)).fetchone()
    return task_rules.due(now, expired_product=bool(bad), critical=bool(item["critical"]))


def task_title(con, item: sqlite3.Row) -> str:
    """Просрочки нет, есть только продукт без срока: «Списать просроченное» пекарню бы запутало."""
    states = {r["state"] for r in con.execute("SELECT state FROM expiry_reads WHERE audit_item_id=?", (item["id"],))}
    return "Убрать продукт, на котором нет срока" if expiry.UNDATED in states and expiry.EXPIRED not in states else item["task_title"]


def set_task(con, item: sqlite3.Row, due_at: str, now: datetime) -> None:
    """К какому сроку: проверяющий может поменять то, что предложил сервис."""
    _editable(con, item)
    due = None
    if due_at:
        try:
            due = datetime.fromisoformat(due_at).replace(tzinfo=None, second=0, microsecond=0)
        except ValueError as error:
            raise BadDue("Срок не похож на дату") from error
        if due <= now:
            raise BadDue("Этот срок уже прошёл, поставьте другой")
        if due > now + timedelta(days=config.DUE_DAYS):
            raise BadDue(f"Срок дальше {config.DUE_DAYS} дней, проверьте месяц и год")
    con.execute("UPDATE audit_items SET due_at=? WHERE id=?",
                (due.isoformat(timespec="minutes") if due else None, item["id"]))


def set_answer(con, item: sqlite3.Row, answer: str, comment: str, seen: int | None = None) -> None:
    _editable(con, item)
    if seen is not None and con.execute("SELECT 1 FROM expiry_reads WHERE audit_item_id=? AND source='ai' AND id>?", (item["id"], seen)).fetchone():
        raise ServiceError("Появилась новая дата, посмотрите её")
    if answer not in scoring.ANSWERS:
        raise ServiceError("Отметьте «Да» или «Нет»")
    bad = con.execute(f"SELECT state FROM expiry_reads WHERE audit_item_id=? AND {BAD} ORDER BY state", (item["id"],)).fetchone()
    if bad and answer != scoring.NO:
        raise ServiceError("Здесь найдена просрочка. Удалите ошибочную дату или отметьте «Нет»" if bad["state"] == expiry.EXPIRED
                           else "Здесь есть продукт без срока. Уберите его, если ошиблись, или отметьте «Нет»")
    if item["kind"] == "expiry" and answer == scoring.YES and not con.execute("SELECT 1 FROM expiry_reads WHERE audit_item_id=?", (item["id"],)).fetchone():
        raise ServiceError("Сначала введите дату с упаковки")
    # комментарий относится к нарушению: передумал и ответил «Да», значит в отчёте ему не место
    con.execute("UPDATE audit_items SET answer=?, comment=? WHERE id=?",
                (answer, comment.strip()[:1000] if answer == scoring.NO else "", item["id"]))


def add_expiry(con, item: sqlite3.Row, tz: str, product: str, label: Label, source: str,
               photo_id: int | None) -> expiry.Verdict:
    """Ответ пункта ставит код: есть хоть одна просрочка, значит «Нет»."""
    _editable(con, item)
    if item["kind"] != "expiry" or source not in SOURCES:
        raise ServiceError("Для этого пункта срок не нужен")
    verdict = expiry.judge(label, local_now(tz))
    if verdict.state == expiry.ASK:
        raise ServiceError(verdict.why)
    _keep(con, item, product, source, photo_id, verdict.until.isoformat(timespec="minutes"), verdict.state, verdict.text)
    return verdict


def add_undated(con, item: sqlite3.Row, product: str, photo_id: int | None) -> None:
    """На упаковке нет срока. Это видит только человек: на фото могла попасть не та сторона."""
    _editable(con, item)
    if item["kind"] != "expiry":
        raise ServiceError("Для этого пункта срок не нужен")
    if not photo_id:
        raise ServiceError("Сначала снимите упаковку")
    _keep(con, item, product, "person", photo_id, "", expiry.UNDATED, expiry.NO_DATE)


def _keep(con, item: sqlite3.Row, product: str, source: str, photo_id: int | None, use_by: str, state: str, verdict: str) -> None:
    if photo_id and (done := con.execute("SELECT * FROM expiry_reads WHERE photo_id=?", (photo_id,)).fetchone()):
        if done["use_by"] == use_by:
            return  # одно фото, один продукт: запрос ушёл дважды
        con.execute("DELETE FROM expiry_reads WHERE id=?", (done["id"],))  # дату исправили: последнее слово за человеком
    if con.execute("SELECT COUNT(*) FROM expiry_reads WHERE audit_item_id=?", (item["id"],)).fetchone()[0] >= config.DATES_PER_ITEM:
        raise ServiceError(f"Хватит {config.DATES_PER_ITEM} дат на один пункт")
    insert(con, "expiry_reads", audit_item_id=item["id"], photo_id=photo_id, product=product.strip()[:80] or "Продукт",
           source=source, use_by=use_by, state=state, verdict=verdict, created_at=utcnow())
    _recount(con, item["id"])


def ai_allowed(con, company_id: int) -> bool:
    """Счётчик отдельно от фото и сетей: удаление сети не возвращает потраченное."""
    day = utcnow()[:10]
    total, own = con.execute("SELECT COALESCE(SUM(reads),0), COALESCE(SUM(CASE WHEN company_id=? THEN reads END),0) "
                             "FROM ai_spent WHERE day=?", (company_id, day)).fetchone()
    demo = con.execute("SELECT is_demo FROM companies WHERE id=?", (company_id,)).fetchone()["is_demo"]
    if own >= config.AI_COMPANY_LIMIT or (total >= config.AI_DAILY_LIMIT and not demo):  # у сети для показа свой запас
        return False
    if young(con, company_id):
        if con.execute("SELECT COALESCE(SUM(s.reads),0) FROM ai_spent s JOIN companies c ON c.id=s.company_id "
                       "WHERE s.day=? AND c.is_demo=0 AND c.created_at>?", (day, day_ago())).fetchone()[0] >= config.AI_NEW_LIMIT:
            return False
    con.execute("INSERT INTO ai_spent VALUES(?,?,1) ON CONFLICT(day, company_id) DO UPDATE SET reads=reads+1", (day, company_id))
    return True


def read_photo(con, company_id: int, item: sqlite3.Row, photo: sqlite3.Row, tz: str) -> None:
    """Одно фото читаем один раз. Пока ИИ думает, база свободна: попытка записана до вызова."""
    if item["kind"] != "expiry":
        raise ServiceError("Для этого пункта срок не нужен")
    _editable(con, item)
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
    if con.execute("SELECT 1 FROM expiry_reads WHERE photo_id=?", (photo["id"],)).fetchone():
        status, why = "late", ""  # человек не дождался и ввёл дату сам: его ответ важнее
    elif got.label:
        try:
            add_expiry(con, item, tz, got.product, got.label, "ai", photo["id"])
            con.execute("UPDATE audit_items SET answer=NULL WHERE id=?", (item["id"],))  # пока человек не нажал «Верно», это не ответ
        except ServiceError as error:
            status, why = "check", str(error)
    con.execute("UPDATE ai_reads SET status=?, why=?, raw_text=?, product=?, tokens_in=?, tokens_out=?, ms=? WHERE photo_id=?",
                (status, why, got.raw, got.product, got.tokens_in, got.tokens_out, got.ms, photo["id"]))


def remove_expiry(con, item: sqlite3.Row, read_id: int) -> None:
    _editable(con, item)
    con.execute("DELETE FROM expiry_reads WHERE id=? AND audit_item_id=?", (read_id, item["id"]))
    _recount(con, item["id"])


def _recount(con, item_id: int) -> None:
    """Дату ввёл человек, значит ответ готов. Дату прочитал ИИ, значит сначала её подтверждает человек."""
    reads = con.execute("SELECT state, source FROM expiry_reads WHERE audit_item_id=?", (item_id,)).fetchall()
    before = con.execute("SELECT answer FROM audit_items WHERE id=?", (item_id,)).fetchone()["answer"]
    waits = before is None and any(r["source"] == "ai" for r in reads)
    answer = None if not reads or waits else scoring.NO if any(r["state"] in expiry.BAD for r in reads) else scoring.YES
    con.execute("UPDATE audit_items SET answer=? WHERE id=?", (answer, item_id))


def finish_audit(con, audit_id: int) -> None:
    """Повторное нажатие ничего не меняет: ни балл, ни задачи."""
    if _finished(con, audit_id):
        return
    audit = con.execute("SELECT a.*, p.tz FROM audits a JOIN points p ON p.id=a.point_id WHERE a.id=?", (audit_id,)).fetchone()
    now = local_now(audit["tz"])
    _look_again(con, audit_id, now)
    left = scoring.problems(for_scoring(items(con, audit_id)))
    if left:
        raise ServiceError("Не закончено: " + ", ".join(f"пункт {n + 1} ({why})" for n, why in left))
    if not con.execute("SELECT 1 FROM audit_items WHERE audit_id=? AND answer<>?", (audit_id, scoring.NA)).fetchone():
        raise ServiceError("Вы ничего не проверили. Отметьте хотя бы один пункт")
    complete(con, audit, now)


def _look_again(con, audit_id: int, now: datetime) -> None:
    """Проверку могли начать вчера: то, что было в сроке, к завершению уже просрочено."""
    for read in con.execute(f"SELECT r.* FROM expiry_reads r JOIN audit_items i ON i.id=r.audit_item_id WHERE i.audit_id=? AND NOT r.{BAD}",
                            (audit_id,)).fetchall():
        verdict = expiry.weigh(datetime.fromisoformat(read["use_by"]), now)
        if verdict.state == expiry.EXPIRED:
            con.execute("UPDATE expiry_reads SET state=?, verdict=? WHERE id=?", (verdict.state, verdict.text, read["id"]))
            _recount(con, read["audit_item_id"])


def complete(con, audit: sqlite3.Row, now: datetime) -> None:
    audit_id, rows = audit["id"], items(con, audit["id"])
    result = scoring.calculate(for_scoring(rows))
    con.execute("UPDATE audits SET finished_at=?, score=?, critical_failed=? WHERE id=?",
                (utcnow(), result.score, int(result.critical_failed), audit_id))
    event(con, audit["company_id"], "first_audit")
    for row in rows:
        if row["answer"] != scoring.NO:
            continue
        expired = con.execute(f"SELECT product, verdict FROM expiry_reads WHERE audit_item_id=? AND {BAD}",
                              (row["id"],)).fetchall()
        details = "; ".join(f"{e['product']}: {e['verdict'].lower()}" for e in expired) or row["comment"]
        due = task_rules.due(now, expired_product=bool(expired), critical=bool(row["critical"])).isoformat(timespec="minutes")
        if row["due_at"] and datetime.fromisoformat(row["due_at"]) > now:
            due = row["due_at"]  # срок выбрал проверяющий, и он ещё не прошёл
        insert(con, "tasks", company_id=audit["company_id"], audit_item_id=row["id"], point_id=audit["point_id"],
               title=task_title(con, row), details=details,
               due_at=due, created_at=utcnow())


# --- задача ---

def send(con, audit: sqlite3.Row) -> None:
    """После отправки замечания появляются у пекарни. До этого их видит только проверяющий."""
    if not audit["finished_at"]:
        raise ServiceError("Сначала завершите проверку")
    if con.execute("SELECT 1 FROM task_list WHERE audit_id=? AND account_id IS NULL", (audit["id"],)).fetchone():
        raise ServiceError("У этой пекарни нет входа, замечания никто не увидит. Создайте его на странице пекарни")
    if con.execute("UPDATE audits SET sent_at=? WHERE id=? AND sent_at IS NULL", (utcnow(), audit["id"])).rowcount == 0:
        return
    if con.execute("SELECT 1 FROM task_list WHERE audit_id=?", (audit["id"],)).fetchone():
        event(con, audit["company_id"], "first_task")
    # с отправкой протянули, и срок прошёл раньше, чем пекарня увидела замечание: отсчитываем заново
    now = local_now(con.execute("SELECT tz FROM points WHERE id=?", (audit["point_id"],)).fetchone()["tz"])
    for task in con.execute(f"SELECT t.id, t.due_at, i.critical, EXISTS(SELECT 1 FROM expiry_reads r WHERE r.audit_item_id=i.id AND r.{BAD}) AS expired "
                            "FROM tasks t JOIN audit_items i ON i.id=t.audit_item_id WHERE i.audit_id=?", (audit["id"],)).fetchall():
        if datetime.fromisoformat(task["due_at"]) <= now:
            due = task_rules.due(now, expired_product=bool(task["expired"]), critical=bool(task["critical"]))
            con.execute("UPDATE tasks SET due_at=? WHERE id=?", (due.isoformat(timespec="minutes"), task["id"]))


def _fresh(con, task: sqlite3.Row) -> sqlite3.Row:
    """Принять и вернуть могли в одну секунду с двух телефонов: второй смотрит на задачу заново."""
    lock(con)
    return con.execute("SELECT * FROM task_list WHERE id=?", (task["id"],)).fetchone()


def submit_task(con, task: sqlite3.Row) -> None:
    """Считаем только фото, снятые после последнего возврата: старое не подходит."""
    task = _fresh(con, task)
    total = con.execute("SELECT COUNT(*) FROM photos WHERE task_id=?", (task["id"],)).fetchone()[0]
    status = task_rules.submit(task["status"], total - task["photos_before_return"])
    con.execute("UPDATE tasks SET status=? WHERE id=?", (status, task["id"]))


def accept_task(con, task: sqlite3.Row) -> None:
    task = _fresh(con, task)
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


def seen(con, audit_id: int) -> dict:
    """Сколько пунктов проверили на самом деле. Меньше половины: такой балл с прошлым не сравниваем."""
    answers = [r["answer"] for r in con.execute("SELECT answer FROM audit_items WHERE audit_id=?", (audit_id,))]
    done = sum(a in (scoring.YES, scoring.NO) for a in answers)
    return {"done": done, "total": len(answers), "few": done * 2 < len(answers)}


def photos_before(con, task: sqlite3.Row) -> list[sqlite3.Row]:
    """Фото нарушения. В пункте про сроки продуктов бывает несколько, показываем только просроченные и без срока."""
    item = (task["audit_item_id"],)
    bad = f"SELECT photo_id FROM expiry_reads WHERE audit_item_id=? AND {BAD}"
    if con.execute(bad, item).fetchone():  # фото просроченного могли удалить: чужой продукт вместо него не показываем
        return con.execute(f"SELECT * FROM photos WHERE id IN ({bad}) ORDER BY id", item).fetchall()
    return con.execute("SELECT * FROM photos WHERE audit_item_id=? ORDER BY id DESC LIMIT 1", item).fetchall()


def new_due(con, task: sqlite3.Row, now: datetime) -> datetime:
    expired = con.execute(f"SELECT 1 FROM expiry_reads WHERE audit_item_id=? AND {BAD}", (task["audit_item_id"],)).fetchone()
    return task_rules.again(now, datetime.fromisoformat(task["due_at"]), expired_product=bool(expired))


def reopen_task(con, task: sqlite3.Row, comment: str, now: datetime) -> None:
    task = _fresh(con, task)
    status = task_rules.reopen(task["status"], comment)
    old = con.execute("SELECT COUNT(*) FROM photos WHERE task_id=?", (task["id"],)).fetchone()[0]
    due = new_due(con, task, now)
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
        checked = [seen(con, a["id"]) for a in last]
        now = local_now(p["tz"])
        dues = [datetime.fromisoformat(t["due_at"]) for t in
                con.execute("SELECT due_at FROM tasks WHERE point_id=? AND status='open'", (p["id"],))]
        waiting = con.execute("SELECT COUNT(*) FROM tasks WHERE point_id=? AND status='review'", (p["id"],)).fetchone()[0]
        found = last[0]["score"] if last else None
        before = last[1]["score"] if len(last) > 1 else None
        # на главном экране пекарня такая, какая она сейчас: принятые исправления уже засчитаны
        now_is = with_fixes(con, last[0]["id"], accepted_only=True) if last else None
        score, critical = (now_is.score, now_is.critical_failed) if now_is else (None, False)
        overdue = sum(d < now for d in dues)
        # опасное из прошлой проверки никуда не делось, пока исправление не приняли
        critical = critical or bool(con.execute("SELECT 1 FROM tasks t JOIN audit_items i ON i.id=t.audit_item_id "
                                                "WHERE t.point_id=? AND t.status<>? AND i.critical=1", (p["id"], task_rules.CLOSED)).fetchone())
        points.append({
            "id": p["id"], "name": p["name"], "tz": p["tz"], "score": score, "started": unfinished(con, company_id, p["id"]),
            "was": found if found != score else None,
            "delta": found - before if found is not None and before is not None and not any(c["few"] for c in checked) else None,
            "checked": checked[0] if checked and checked[0]["few"] else None,
            "open": len(dues), "waiting": waiting, "overdue": overdue, "critical": critical,
            "level": "bad" if overdue or critical else scoring.level(score, critical), "audited": last[0]["finished_at"] if last else None})
    order = {"bad": 0, "mid": 1, "none": 2, "good": 3}
    return sorted(points, key=lambda p: (order[p["level"]], p["score"] if p["score"] is not None else 101))


def oldest(points: list[dict]) -> dict | None:
    """Кого проверять следующим: кого не проверяли дольше всех."""
    return min(points, key=lambda p: p["audited"] or "", default=None)


def in_work(con, company_id: int, account_id: int | None = None) -> list[dict]:
    """Проверки с замечаниями, свежие сверху. С account_id только отправленное этой пекарне."""
    rows = con.execute(
        "SELECT a.*, p.name, p.tz, COUNT(*) AS total, SUM(t.status='open') AS open, SUM(t.status='review') AS review, "
        "SUM(t.status='open' AND t.return_comment<>'') AS returned FROM task_list t JOIN audits a ON a.id=t.audit_id "
        "JOIN points p ON p.id=a.point_id WHERE a.company_id=? AND (? IS NULL OR (p.user_id=? AND a.sent_at IS NOT NULL)) "
        "GROUP BY a.id ORDER BY a.finished_at DESC, a.id DESC", (company_id, account_id, account_id))
    return [dict(r) for r in rows]
