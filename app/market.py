"""Заявки с сайта и воронка. Посещения считаем сами: без чужих счётчиков, без куки, адреса людей в базу не пишем."""
import json
import logging
import re
import sqlite3
import threading
import unicodedata
import urllib.request
from datetime import datetime, timedelta, timezone

from . import catalog, config, guard
from .db import connect, insert, utcnow
from .service import ServiceError

STEPS = {"open": "Открыли страницу", "try": "Попробовали проверку", "form": "Начали заполнять заявку"}
WORK = {"signup": "Подключили сеть", "first_template": "Получили чек-лист", "first_audit": "Закончили первую проверку",
        "first_task": "Отправили первую задачу", "first_closed_task": "Закрыли первую задачу"}
SIZES = ("1–2", "3–10", "11–30", "больше")
KEEP_DAYS = 90  # потом заявка стирается
SOURCES_PER_DAY = 40  # метку в ссылку может вписать кто угодно, база от этого расти не должна
OTHER = "другое"
AGAIN = 600  # секунд до новой попытки, если Telegram не ответил
# Проба на лендинге: вопросы, цена нарушения и задачи те же, что в самом сервисе
_ALL = {item.key: item for item in catalog.BASE}
QUIZ = [(_ALL[key], "сегодня до 20:00" if _ALL[key].kind == "expiry" else "за три дня") for key in ("showcase", "milk_date", "labels", "shop_clean", "sink")]
_PICTURES = {"coffee": "coffee", "seats": "table", "fryer": "pan", "cakes_bought": "case", "frozen": "frost", "delivery": "box"}
FEATURES = [(feature, _PICTURES[feature.key]) for feature in catalog.FEATURES if feature.key in _PICTURES]
bell = threading.Event()
log = logging.getLogger("uvicorn.error")


def ago(days: int) -> str:
    return (datetime.fromisoformat(utcnow()) - timedelta(days=days)).isoformat(timespec="seconds")


def clean_source(text: str) -> str:
    """Откуда пришли: метка from или utm_source из ссылки."""
    text = text.strip().lower()
    return text if re.fullmatch(r"[a-z0-9_.-]{1,30}", text) else "" if not text else OTHER


def step(con: sqlite3.Connection, name: str, source: str, place: str) -> None:
    """Один адрес за день считается на каждом шаге один раз: обновил страницу пять раз, а человек всё равно один."""
    if name not in STEPS or not guard.STEP.hit(f"{name}|{place}"):
        return
    day, source = utcnow()[:10], clean_source(source)
    known = {row[0] for row in con.execute("SELECT DISTINCT source FROM steps WHERE day=?", (day,))}
    if source not in known and len(known) >= SOURCES_PER_DAY:
        source = OTHER
    con.execute("INSERT INTO steps(day,source,step,people) VALUES(?,?,?,1) "
                "ON CONFLICT(day,source,step) DO UPDATE SET people=people+1", (day, source, name))


def clean_contact(text: str) -> str:
    """Телефон, Telegram или почта. Лучше переспросить сразу, чем потерять человека из-за опечатки."""
    # из контактов телефон копируется с невидимыми знаками направления и неразрывным дефисом
    text = re.sub("[\u2010-\u2015\u2212]", "-", "".join(c for c in text if unicodedata.category(c) != "Cf"))
    text = " ".join(text.split())[:80]
    nick = re.fullmatch(r"(?:https?://)?(?:t\.me/|@)([A-Za-z]\w{3,31})/?", text, re.ASCII)
    if nick:
        return "@" + nick[1]
    if re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", text):
        return text
    digits = re.sub(r"\D", "", text)
    if re.fullmatch(r"[\d\s()+.-]+", text) and len(set(digits)) > 2:
        if len(digits) == 10 and digits[0] == "9" and "+" not in text:  # без кода страны так пишут только в России
            digits = "7" + digits
        if len(digits) == 11 and digits[0] in "78":  # одним видом: один человек пишет номер то с восьмёркой, то с плюсом
            return "+7" + digits[1:]
        if (10 if "+" in text else 11) <= len(digits) <= 15 and digits[0] not in "078":
            return "+" + digits
        raise ServiceError("Проверьте контакт. В номере не хватает цифры или есть лишняя")
    if re.fullmatch(r"[A-Za-z]\w{4,31}", text, re.ASCII):  # сами собаку не ставим: так пишут и просто имя
        raise ServiceError("Похоже на ник. Поставьте перед ним @, например @marina_hleb")
    raise ServiceError("Проверьте контакт. Подойдёт телефон с кодом, ник в Telegram вида @nik или почта")


def add_lead(con: sqlite3.Connection, name: str, contact: str, size: str, agreed: bool, source: str) -> str:
    """Возвращает контакт, каким он записан: человек увидит его и заметит опечатку."""
    name = " ".join(name.split())[:80]
    if not name:
        raise ServiceError("Напишите, как к вам обращаться")
    contact = clean_contact(contact)
    if size not in SIZES:
        raise ServiceError("Выберите, сколько у вас пекарен")
    if not agreed:
        raise ServiceError("Без согласия на обработку данных мы не можем сохранить ваш контакт")
    same = con.execute("SELECT id FROM leads WHERE contact=? AND created_at>?", (contact, ago(1))).fetchone()
    if same:  # нажал дважды или решил поправить имя: заявка всё равно одна
        con.execute("UPDATE leads SET name=?, size=? WHERE id=?", (name, size, same["id"]))
        return contact
    insert(con, "leads", name=name, contact=contact, size=size, source=clean_source(source), created_at=utcnow())
    return contact


# --- Telegram ---

def tell(lead: sqlite3.Row) -> None:
    text = f"Заявка с сайта\n{lead['name']}\n{lead['contact']}\nПекарен: {lead['size']}" + (f"\nОткуда: {lead['source']}" if lead["source"] else "")
    request = urllib.request.Request(f"{config.TG_API}/bot{config.TG_BOT_TOKEN}/sendMessage",
                                     json.dumps({"chat_id": config.TG_CHAT_ID, "text": text}).encode(),
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as answer:  # noqa: S310 адрес из настроек
        answer.read()


def deliver() -> None:
    """Шлём всё, что ещё не дошло. Заявка уже в базе, поэтому сбой Telegram её не потеряет."""
    con, failed = connect(), None
    try:
        con.execute("DELETE FROM leads WHERE created_at<?", (ago(KEEP_DAYS),))
        con.commit()
        if not (config.TG_BOT_TOKEN and config.TG_CHAT_ID):
            return
        for lead in con.execute("SELECT * FROM leads WHERE sent_at IS NULL ORDER BY id").fetchall():
            try:
                tell(lead)
            except OSError as error:  # одна заявка не прошла, остальные ждать не должны
                failed = error
                continue
            con.execute("UPDATE leads SET sent_at=? WHERE id=?", (utcnow(), lead["id"]))
            con.commit()
        if failed:
            raise failed
    finally:
        con.close()


def postman(stop: threading.Event) -> None:
    while True:
        bell.clear()
        if stop.is_set():
            return
        try:
            deliver()
        except Exception as error:  # noqa: BLE001 в тексте ошибки может быть адрес с токеном, поэтому пишем только её вид
            log.warning("Заявка не ушла в Telegram, попробуем позже: %s", type(error).__name__)
        bell.wait(AGAIN)


# --- цифры ---

def numbers(con: sqlite3.Connection, days: int = 30) -> dict:
    """От первого захода до закрытой задачи. Заполненная сеть для показа не считается."""
    since = ago(days)
    seen = dict(con.execute("SELECT step, SUM(people) FROM steps WHERE day>=? GROUP BY step", (since[:10],)).fetchall())
    done = dict(con.execute("SELECT e.type, COUNT(*) FROM events e JOIN companies c ON c.id=e.company_id "
                            "WHERE c.is_demo=0 AND c.created_at>=? GROUP BY e.type", (since,)).fetchall())
    leads = con.execute("SELECT * FROM leads WHERE created_at>=? ORDER BY id DESC", (since,)).fetchall()
    site = [(title, seen.get(name, 0)) for name, title in STEPS.items()] + [("Оставили заявку", len(leads))]
    work = [(title, done.get(name, 0)) for name, title in WORK.items()]
    sources = con.execute("SELECT source, SUM(CASE WHEN step='open' THEN people ELSE 0 END) AS people, "
                          "(SELECT COUNT(*) FROM leads l WHERE l.source=s.source AND l.created_at>=?) AS leads "
                          "FROM steps s WHERE day>=? GROUP BY source ORDER BY people DESC LIMIT 20", (since, since[:10])).fetchall()
    # готовый чек-лист сеть получает сама, поэтому тех, кто сделал свой, считаем отдельно: это не шаг, проверять можно и по готовому
    return {"days": days, "site": site, "work": work, "own": done.get("own_checklist", 0), "sources": sources, "leads": leads}
