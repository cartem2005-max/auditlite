"""Telegram: вход из бота без пароля и сообщения о задачах. С новыми людьми в боте разговаривает n8n, сюда это не попадает."""
import base64
import hashlib
import hmac
import json
import logging
import sqlite3
import threading
import time
import urllib.request
from datetime import datetime, timedelta
from http.client import HTTPException, IncompleteRead
from urllib.error import HTTPError
from urllib.parse import parse_qsl, quote

from . import config, service, task_rules
from .db import connect, day_ago, utcnow

log = logging.getLogger("uvicorn.error")
FRESH = 3600  # секунд живут данные о том, кто открыл сервис из бота
TICK = 3  # как часто смотрим, не пора ли что-то отправить
LATE = 60  # как часто ищем просроченное
PHOTOS_WAIT = 45  # пекарня закрывает замечания подряд: ждём и пишем проверяющему один раз
SHOWN = 5  # замечаний в одном сообщении
WATCH = 300  # как часто спрашиваем Telegram, доходят ли до бота сообщения людей
STUCK = 15  # минут: столько сообщение может ждать отправки, дальше это поломка


def enabled() -> bool:
    return bool(config.TG_BOT_TOKEN and config.TG_BOT_NAME and config.PUBLIC_URL)


def call(method: str, **data):
    request = urllib.request.Request(f"{config.TG_API}/bot{config.TG_BOT_TOKEN}/{method}", json.dumps(data).encode(),
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as answer:  # noqa: S310 адрес из настроек
        return json.load(answer)


# --- кто открыл сервис ---

def _sign(key: bytes, text: str) -> bytes:
    return hmac.new(key, text.encode(), hashlib.sha256).digest()


def person(data: str) -> dict | None:
    """Telegram подписывает данные токеном бота. Подпись не сошлась или данным больше часа: не верим."""
    fields = dict(parse_qsl(data, keep_blank_values=True))
    theirs = fields.pop("hash", "").encode()
    key = _sign(b"WebAppData", config.TG_BOT_TOKEN)
    for skip in ((), ("signature",)):  # вторая подпись, для чужих сервисов: старые версии её не присылали
        ours = _sign(key, "\n".join(f"{name}={value}" for name, value in sorted(fields.items()) if name not in skip)).hex()
        if hmac.compare_digest(ours.encode(), theirs):
            break
    else:
        return None
    try:
        user = json.loads(fields["user"])
        if not -300 < time.time() - int(fields["auth_date"]) < FRESH:
            return None
        return {"id": int(user["id"]), "name": str(user.get("first_name", ""))[:80], "nick": str(user.get("username", ""))[:40]}
    except (KeyError, ValueError, TypeError):
        return None


def pack(who: dict, to: str) -> str:
    """Кто открыл и куда шёл. Лежит в куке, пока человек вводит пароль, подделать нельзя."""
    body = base64.urlsafe_b64encode(json.dumps({**who, "to": to, "till": int(time.time()) + FRESH}).encode()).decode()
    return f"{body}.{_sign(_sign(b'ticket', config.TG_BOT_TOKEN), body).hex()}"


def unpack(ticket: str | None) -> dict | None:
    body, _, theirs = (ticket or "").partition(".")
    if not theirs or not hmac.compare_digest(_sign(_sign(b"ticket", config.TG_BOT_TOKEN), body).hex().encode(), theirs.encode()):
        return None
    who = json.loads(base64.urlsafe_b64decode(body))
    return who if who["till"] > time.time() else None


# --- чей это Telegram ---

def owner(con: sqlite3.Connection, chat_id: int | None) -> sqlite3.Row | None:
    return con.execute("SELECT u.* FROM telegrams t JOIN users u ON u.id=t.user_id WHERE t.chat_id=?", (chat_id,)).fetchone()


def link(con: sqlite3.Connection, chat_id: int, user_id: int) -> None:
    """Один Telegram это одна учётка. Вошли под другой, и сообщения прежней сюда больше не идут."""
    mine = owner(con, chat_id)
    if mine and mine["id"] == user_id:
        return
    con.execute("DELETE FROM telegrams WHERE chat_id=?", (chat_id,))
    con.execute("INSERT INTO telegrams(chat_id, user_id, created_at) VALUES(?,?,?)", (chat_id, user_id, utcnow()))


def unlink(con: sqlite3.Connection, chat_id: int | None) -> None:
    con.execute("DELETE FROM telegrams WHERE chat_id=?", (chat_id,))


def bot_link() -> str:
    return f"https://t.me/{config.TG_BOT_NAME}" if enabled() else ""


def offer(con: sqlite3.Connection, user_id: int) -> str:
    """Ссылка на бота для проверяющего, пока он его не подключил. Под входом пекарни ходит вся смена, там смотрим на каждый телефон."""
    return "" if con.execute("SELECT 1 FROM telegrams WHERE user_id=?", (user_id,)).fetchone() else bot_link()


# --- что пишем ---

def many(n: int, one: str, few: str, lots: str) -> str:
    word = one if n % 10 == 1 and n % 100 != 11 else few if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else lots
    return f"{n} {word}"


def until(due_at: str, now: datetime) -> str:
    moment = datetime.fromisoformat(due_at)
    day = {0: "сегодня", 1: "завтра"}.get((moment.date() - now.date()).days, moment.strftime("%d.%m"))
    return f"{day} до {moment:%H:%M}"


def listed(lines: list[str]) -> str:
    rest = len(lines) - SHOWN
    return "\n".join(["• " + line for line in lines[:SHOWN]] + ([f"и ещё {rest}"] if rest > 0 else []))


def put(con: sqlite3.Connection, users: list[int], key: str, text: str, path: str, wait: int = 0, once: bool = False) -> None:
    """Ставит сообщение в очередь каждому подключённому Telegram. Неотправленное с тем же ключом заменяет, а не повторяет."""
    now = utcnow()
    after = (datetime.fromisoformat(now) + timedelta(seconds=wait)).isoformat(timespec="seconds")
    again = "DO NOTHING" if once else ("DO UPDATE SET text=excluded.text, path=excluded.path, created_at=excluded.created_at, "
                                       "send_at=CASE WHEN sent_at IS NULL THEN send_at ELSE excluded.send_at END, sent_at=NULL")
    for user_id in users:
        for chat in con.execute("SELECT chat_id FROM telegrams WHERE user_id=?", (user_id,)).fetchall():
            con.execute("INSERT INTO notices(chat_id, key, text, path, created_at, send_at) VALUES(?,?,?,?,?,?) "
                        f"ON CONFLICT(chat_id, key) {again}", (chat["chat_id"], key, text, path, now, after))


def _tasks(con: sqlite3.Connection, audit_id: int, status: str = "") -> list[sqlite3.Row]:
    return con.execute("SELECT * FROM task_list WHERE audit_id=? AND (?='' OR status=?) ORDER BY due_at, id",
                       (audit_id, status, status)).fetchall()


def _point(con: sqlite3.Connection, point_id: int) -> sqlite3.Row:
    return con.execute("SELECT * FROM points WHERE id=?", (point_id,)).fetchone()


def _checkers(con: sqlite3.Connection, company_id: int) -> list[int]:
    return [u["id"] for u in con.execute("SELECT id FROM users WHERE company_id=? AND role=?", (company_id, service.CHECKER))]


def hello(con: sqlite3.Connection, chat_id: int, name: str, role: str) -> None:
    text = "Готово. Напишем сюда, когда пекарня пришлёт фото или не успеет к сроку" if role == service.CHECKER else f"Готово. Новые замечания для «{name}» придут сюда"
    now = utcnow()
    con.execute("INSERT INTO notices(chat_id, key, text, path, created_at, send_at) VALUES(?,'hello',?,'',?,?) ON CONFLICT DO NOTHING", (chat_id, text, now, now))


def sent(con: sqlite3.Connection, audit: sqlite3.Row) -> None:
    """Проверяющий отправил замечания: пекарне одно сообщение на всю проверку."""
    tasks, point = _tasks(con, audit["id"]), _point(con, audit["point_id"])
    if not tasks:
        return
    now = service.local_now(point["tz"])
    path = f"/my/tasks/{tasks[0]['id']}" if len(tasks) == 1 else f"/my/audits/{audit['id']}"
    put(con, [point["user_id"]], f"sent-{audit['id']}",
        f"{point['name']}. После проверки {many(len(tasks), 'замечание', 'замечания', 'замечаний')}\n"
        + listed([f"{t['title']}, {until(t['due_at'], now)}" for t in tasks]), path, once=True)


def photo(con: sqlite3.Connection, task: sqlite3.Row) -> None:
    """Пекарня прислала фото."""
    waiting, point = _tasks(con, task["audit_id"], task_rules.REVIEW), _point(con, task["point_id"])
    one = len(waiting) == 1
    put(con, _checkers(con, task["company_id"]), f"photo-{task['audit_id']}",
        f"{point['name']} прислала фото, посмотрите\n" + listed([t["title"] for t in waiting]),
        f"/app/tasks/{waiting[0]['id']}" if one else f"/app/audits/{task['audit_id']}/review", PHOTOS_WAIT)


def seen(con: sqlite3.Connection, task: sqlite3.Row) -> None:
    """Проверяющий уже смотрит фото: звать его второй раз незачем."""
    if not _tasks(con, task["audit_id"], task_rules.REVIEW):
        con.execute("DELETE FROM notices WHERE key=? AND sent_at IS NULL", (f"photo-{task['audit_id']}",))


def accepted(con: sqlite3.Connection, task: sqlite3.Row) -> None:
    """Пишем, только когда принято всё."""
    seen(con, task)
    if all(t["status"] == task_rules.CLOSED for t in _tasks(con, task["audit_id"])):
        point = _point(con, task["point_id"])
        put(con, [point["user_id"]], f"done-{task['audit_id']}", f"{point['name']}. Все замечания приняты", f"/my/audits/{task['audit_id']}")


def returned(con: sqlite3.Connection, task_id: int) -> None:
    task = con.execute("SELECT * FROM task_list WHERE id=?", (task_id,)).fetchone()
    point = _point(con, task["point_id"])
    seen(con, task)
    con.execute("DELETE FROM notices WHERE key=? AND sent_at IS NULL", (f"done-{task['audit_id']}",))  # приняли и тут же передумали
    put(con, [point["user_id"]], f"back-{task_id}",
        f"{point['name']}. Замечание вернули\n• {task['title']}, {until(task['due_at'], service.local_now(point['tz']))}\nПричина: {task['return_comment']}",
        f"/my/tasks/{task_id}")


def late(con: sqlite3.Connection) -> None:
    """Срок вышел, фото нет: пишем обоим один раз. О том, что просрочено давно, молчим, иначе после подключения посыплется старое."""
    groups: dict[tuple, list[sqlite3.Row]] = {}
    for task in con.execute("SELECT t.*, p.tz FROM task_list t JOIN points p ON p.id=t.point_id WHERE t.status='open' AND t.sent_at IS NOT NULL "
                            "AND EXISTS(SELECT 1 FROM telegrams g JOIN users u ON u.id=g.user_id WHERE u.company_id=t.company_id) ORDER BY t.id").fetchall():
        due, now = datetime.fromisoformat(task["due_at"]), service.local_now(task["tz"])
        if task_rules.overdue(task["status"], due, now) and now - due < timedelta(days=1):
            groups.setdefault((task["audit_id"], task["due_at"]), []).append(task)
    for (audit_id, due_at), tasks in groups.items():
        point, key = _point(con, tasks[0]["point_id"]), f"late-{audit_id}-{due_at}"
        lines = listed([t["title"] for t in tasks])
        one = len(tasks) == 1
        put(con, [point["user_id"]], key, f"{point['name']}. Срок вышел, а фото нет\n{lines}\nИсправьте и пришлите фото",
            f"/my/tasks/{tasks[0]['id']}" if one else f"/my/audits/{audit_id}", once=True)
        put(con, _checkers(con, tasks[0]["company_id"]), key, f"{point['name']} не успела, срок был до {due_at[11:16]}\n{lines}",
            f"/app/tasks/{tasks[0]['id']}" if one else f"/app/points/{point['id']}", once=True)


# --- отправка ---

def opens(path: str = "") -> dict:
    return {"url": config.PUBLIC_URL + "/tg" + (f"?to={quote(path)}" if path else "")}


def _refused(error: Exception) -> int:
    """Код отказа, если отказал сам Telegram. Прокси по дороге тоже отвечает 403, но про человека он ничего не знает."""
    try:
        said = json.loads(error.read()) if isinstance(error, HTTPError) else None
    except (OSError, HTTPException, ValueError):
        return 0
    return said.get("error_code", 0) if isinstance(said, dict) and said.get("ok") is False else 0


def deliver() -> None:
    """Сообщения лежат в базе, поэтому сбой Telegram их не теряет, а человек в сервисе ответа Telegram не ждёт."""
    con = connect()
    try:
        for note in con.execute("SELECT * FROM notices WHERE sent_at IS NULL AND send_at<=? ORDER BY send_at, id LIMIT 20", (utcnow(),)).fetchall():
            try:
                call("sendMessage", chat_id=note["chat_id"], text=note["text"],
                     reply_markup={"inline_keyboard": [[{"text": "Открыть", "web_app": opens(note["path"])}]]})
            except (OSError, HTTPException, ValueError) as error:
                code = _refused(error)
                if code == 403:  # остановил бота: отвязываем, и сервис снова предложит подключить
                    unlink(con, note["chat_id"])
                    con.commit()
                    continue
                # удалил чат. А если ответ оборвался на середине, само сообщение Telegram уже принял
                refused = code == 400 or isinstance(error, (IncompleteRead, ValueError))
                log.warning("Сообщение не ушло в Telegram: %s %s", type(error).__name__, getattr(error, "code", ""))
                if not refused:
                    later = (datetime.fromisoformat(utcnow()) + timedelta(minutes=1)).isoformat(timespec="seconds")
                    con.execute("UPDATE notices SET send_at=? WHERE id=?", (later, note["id"]))
                    con.commit()
                    return  # Telegram не отвечает, остальным тоже ждать
            con.execute("UPDATE notices SET sent_at=? WHERE id=? AND text=?", (utcnow(), note["id"], note["text"]))
            con.commit()
    finally:
        con.close()


def look() -> None:
    """Раз в минуту: просроченное и уборка старого."""
    con = connect()
    try:
        late(con)
        con.execute("DELETE FROM notices WHERE created_at<? AND (sent_at IS NULL OR created_at<?)",
                    (day_ago(), (datetime.fromisoformat(utcnow()) - timedelta(days=30)).isoformat(timespec="seconds")))
        con.commit()
    finally:
        con.close()


def set_button() -> bool:
    """Кнопку «Открыть» внизу чата сервис ставит сам."""
    try:
        call("setChatMenuButton", menu_button={"type": "web_app", "text": "Открыть", "web_app": opens()})
    except (OSError, HTTPException, ValueError) as error:
        log.warning("Кнопка в боте не поставилась: %s", type(error).__name__)
        return False
    return True


# --- жив ли бот ---

class State:
    """Людям отвечает n8n. Если он упал, написать об этом сам он не сможет, поэтому смотрим отсюда."""
    def __init__(self):
        self.trouble = ""  # пусто: всё работает
        self.told = False


state = State()


def trouble(con: sqlite3.Connection) -> str:
    """Что с ботом не так. Адреса и токена в этих словах быть не должно: их видно на /health."""
    try:
        info = call("getWebhookInfo")["result"]
    except HTTPError as error:
        return "Telegram не принимает токен" if error.code in (401, 404) else f"Telegram отвечает ошибкой {error.code}"
    except (OSError, HTTPException, ValueError):
        return "Telegram не отвечает"
    if not info.get("url"):
        return "бот не подключён к n8n, на сообщения людей никто не отвечает"
    if info.get("pending_update_count") and time.time() - info.get("last_error_date", 0) < 3 * WATCH:
        return f"сообщения людей не доходят до n8n, ждут: {info['pending_update_count']}"
    old = (datetime.fromisoformat(utcnow()) - timedelta(minutes=STUCK)).isoformat(timespec="seconds")
    stuck = con.execute("SELECT COUNT(*) FROM notices WHERE sent_at IS NULL AND created_at<?", (old,)).fetchone()[0]
    return f"не отправляются сообщения о задачах: {stuck}" if stuck else ""


def watch() -> None:
    """Один промах бывает и сам проходит. Со второго подряд пишем владельцу, потом ещё раз, когда починилось."""
    con = connect()
    try:
        was, state.trouble = state.trouble, trouble(con)
    finally:
        con.close()
    broken = bool(state.trouble)
    if broken:
        log.warning("Бот: %s", state.trouble)
    if broken == state.told or broken and not was:
        return
    if config.TG_CHAT_ID:
        call("sendMessage", chat_id=config.TG_CHAT_ID, text=f"Бот сломался: {state.trouble}" if broken else "Бот снова работает")
    state.told = broken


def postman(stop: threading.Event) -> None:
    button, looked, watched = False, None, None
    while not stop.is_set():
        try:
            if looked is None or time.monotonic() - looked > LATE:
                looked = time.monotonic()
                button = button or set_button()
                look()
            deliver()
            if watched is None or time.monotonic() - watched > WATCH:
                watched = time.monotonic()
                watch()
        except Exception as error:  # noqa: BLE001 в тексте ошибки может быть адрес с токеном, поэтому пишем только её вид
            log.warning("Telegram: %s", type(error).__name__)
        stop.wait(TICK)
