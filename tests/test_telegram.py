"""Вход из бота и сообщения о задачах. Настоящего Telegram здесь нет: подпись делаем сами, отправку подменяем."""
import hashlib
import hmac
import json
import time
from io import BytesIO
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode

import pytest

from app import config, telegram
from test_flow import one, rows, write
from helpers import audit, clock, owner_of, quick_disk, quick_passwords, shift_of  # noqa: F401

TOKEN = "42:TEST"


def says_no(code, text="Forbidden: bot was blocked by the user"):
    """Отказ самого Telegram: внутри всегда его JSON."""
    return HTTPError("u", code, text, {}, BytesIO(json.dumps({"ok": False, "error_code": code, "description": text}).encode()))


@pytest.fixture
def bot(monkeypatch):
    """Включает бота. Возвращает список того, что ушло в Telegram."""
    sent = []
    for name, value in (("TG_BOT_TOKEN", TOKEN), ("TG_BOT_NAME", "bez_bot"), ("PUBLIC_URL", "https://site.test/audit")):
        monkeypatch.setattr(config, name, value)
    monkeypatch.setattr(telegram, "postman", lambda stop: None)  # отправляем сами, когда тесту надо
    monkeypatch.setattr(telegram, "call", lambda method, **data: sent.append(data))
    return sent


def opened(chat=7, token=TOKEN, ago=0, extra=(), **user) -> str:
    fields = {"auth_date": str(int(time.time()) - ago), "query_id": "q", "user": json.dumps({"id": chat, "first_name": "Марина", "username": "marina", **user}),
              **dict(extra)}
    key = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    text = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    return urlencode({**fields, "hash": hmac.new(key, text.encode(), hashlib.sha256).hexdigest()})


def connect(client, chat):
    """Вошедший человек открывает сервис из бота и соглашается."""
    assert client.post("/tg", data={"data": opened(chat)}).url.path == "/tg/connect"
    client.post("/tg/connect")


def post(sent) -> list[tuple[int, str, str]]:
    """Отправляет всё, что в очереди: кому, что, куда ведёт кнопка."""
    sent.clear()
    write("UPDATE notices SET send_at='2000-01-01' WHERE sent_at IS NULL")
    telegram.deliver()
    return [(m["chat_id"], m["text"], m["reply_markup"]["inline_keyboard"][0][0]["web_app"]["url"].removeprefix("https://site.test/audit/tg")) for m in sent]


@pytest.fixture
def pair(new_client, bot):
    """Проверяющий с Telegram 1 и пекарня с Telegram 2, приветствия уже ушли."""
    owner = owner_of(new_client)
    shift = shift_of(new_client)
    connect(owner, 1)
    connect(shift, 2)
    post(bot)
    return owner, shift


# --- кто открыл ---

def test_signature_known_answer(bot, monkeypatch):
    """Готовый пример из тестов библиотеки aiogram: наша проверка сходится не только сама с собой."""
    monkeypatch.setattr(telegram.time, "time", lambda: 1650385342)
    data = ("auth_date=1650385342&user=%7B%22id%22%3A42%2C%22first_name%22%3A%22Test%22%7D&query_id=test"
            "&hash=46d2ea5e32911ec8d30999b56247654460c0d20949b6277af519e76271182803")
    assert telegram.person(data) == {"id": 42, "name": "Test", "nick": ""}
    assert telegram.person(data.replace("Test", "Best")) is None


@pytest.mark.parametrize("data", ["", "hash=", "мусор", "user=1&hash=ё", opened(token="43:OTHER"), opened(ago=3700), opened(ago=-900),
                                  opened().replace("marina", "karina")])
def test_strangers_do_not_get_in(new_client, bot, data):
    owner_of(new_client)
    write("INSERT INTO telegrams VALUES(7, 2, '2026-01-01')")
    client = new_client()
    page = client.post("/tg", data={"data": data})
    assert page.url.path == "/login" and "не подтвердил" in page.text and client.get("/my").url.path == "/login"


def test_second_signature_is_allowed(bot):
    assert telegram.person(opened(extra={"signature": "abc"}.items()))["id"] == 7


def test_first_time_password_then_straight_in(new_client, bot):
    owner_of(new_client)
    phone = new_client()
    assert "Открываем" in phone.get("/tg").text
    assert phone.post("/tg", data={"data": opened(7)}).url.path == "/enter"
    ask = phone.post("/login", data={"email": "lesnaya", "password": "smena-hleb-3"})
    assert ask.url.path == "/tg/connect" and "Марина, @marina" in ask.text and "Лесная" in ask.text
    assert not rows("SELECT * FROM telegrams")  # без согласия ничего не подключаем
    assert phone.post("/tg/connect").url.path == "/my"
    assert post(bot) == [(7, "Готово. Новые замечания для «Лесная» придут сюда", "")]
    assert new_client().post("/tg", data={"data": opened(7)}).url.path == "/my"  # в следующий раз пароль не нужен


@pytest.mark.parametrize("to, first", [("/signup", "/signup"), ("", "/enter"), ("/signup/x", "/enter"), ("https://evil.ru/signup", "/enter")])
def test_newcomer_signs_up_inside_telegram(new_client, bot, to, first):
    """Человек пришёл в бота, учётки нет: регистрируется там же, и бот сразу знает, кому писать."""
    phone = new_client()
    assert phone.post("/tg", data={"data": opened(7), "to": to}).url.path == first
    ask = phone.post("/signup", data={"company": "Хлебница", "name": "Ольга", "email": "olga@example.com", "password": "hleb-i-sol-7"})
    assert ask.url.path == "/tg/connect" and "Марина, @marina" in ask.text and not rows("SELECT * FROM telegrams")
    assert phone.post("/tg/connect").url.path == "/app/start"  # дальше вписывает пекарни
    assert [(chat, text[:6]) for chat, text, _ in post(bot)] == [(7, "Готово")]
    assert new_client().post("/tg", data={"data": opened(7), "to": "/signup"}).url.path == "/app/start"  # второй раз не регистрируем


def test_signup_without_telegram_goes_straight_on(new_client, bot):
    page = new_client().post("/signup", data={"company": "Хлебница", "name": "Ольга", "email": "olga@example.com", "password": "hleb-i-sol-7"})
    assert page.url.path == "/app/start"


def test_someone_elses_link_changes_nothing(new_client, bot, pair):
    """Вошедшему подсунули ссылку с чужим Telegram: сам он не подключится и в чужую учётку не попадёт."""
    owner, _ = pair
    assert "@marina" in owner.post("/tg", data={"data": opened(99)}).text and not rows("SELECT * FROM telegrams WHERE chat_id=99")
    assert owner.post("/tg", data={"data": opened(2)}).url.path == "/app"
    assert new_client().post("/tg/connect").url.path == "/login"


def test_forged_ticket_is_ignored(new_client, bot):
    owner = owner_of(new_client)
    body = telegram.pack({"id": 99, "name": "", "nick": ""}, "").split(".")[0]
    for ticket in (body, body + ".", body + "." + "0" * 64, "."):
        owner.cookies.set("tg", ticket)
        assert owner.post("/tg/connect").url.path == "/app" and not rows("SELECT * FROM telegrams")


@pytest.mark.parametrize("to, path", [("/my/audits/1", "/my/audits/1"), ("/app/tasks/1", "/my"), ("//evil.ru", "/my"), ("https://evil.ru", "/my"),
                                      ("/my/../app", "/my"), ("/my/audits/1?x=1", "/my"), ("/mymy", "/my"), ("", "/my")])
def test_button_leads_only_to_own_pages(pair, new_client, to, path):
    audit(pair[0], no=(3,), send=True)
    assert new_client().post("/tg", data={"data": opened(2), "to": to}).url.path == path


# --- что приходит ---

def test_messages_through_the_whole_path(pair, bot, picture):
    owner, shift = pair
    audit(owner, no=(3, 5))
    assert post(bot) == []  # пока не отправили, пекарня ничего не знает
    owner.post("/app/audits/1/send")
    owner.post("/app/audits/1/send")
    first, second = [t["title"] for t in rows("SELECT title FROM task_list ORDER BY due_at, id")]
    [(chat, text, link)] = post(bot)
    assert chat == 2 and text.startswith("Лесная. После проверки 2 замечания\n• ") and first in text and second in text and link == "?to=/my/audits/1"

    shift.post("/my/tasks/1", files=picture)
    shift.post("/my/tasks/2", files=picture)
    [(chat, text, link)] = post(bot)  # два фото подряд, а сообщение одно
    assert chat == 1 and "Лесная прислала фото" in text and first in text and second in text and link == "?to=/app/audits/1/review"

    owner.post("/app/tasks/1/reopen", data={"comment": "не видно полку"})
    owner.post("/app/tasks/2/accept")
    [(chat, text, link)] = post(bot)
    assert chat == 2 and "Замечание вернули" in text and "не видно полку" in text and link == "?to=/my/tasks/1"

    shift.post("/my/tasks/1", files=picture)
    assert [m[0] for m in post(bot)] == [1]
    owner.post("/app/tasks/1/accept")
    assert post(bot) == [(2, "Лесная. Все замечания приняты", "?to=/my/audits/1")]


def test_photo_waits_and_is_dropped_when_already_seen(pair, bot, picture):
    """Проверяющий сам открыл и принял, пока сообщение ждало: звать его уже незачем."""
    owner, shift = pair
    audit(owner, no=(3,), send=True)
    post(bot)
    shift.post("/my/tasks/1", files=picture)
    bot.clear()
    telegram.deliver()
    assert bot == []
    owner.post("/app/tasks/1/accept")
    assert [m[0] for m in post(bot)] == [2]


def test_late_once_to_both(clock, pair, bot):
    clock.set(2026, 12, 23, 9)
    audit(pair[0], no=(3, 5), send=True)
    post(bot)
    write("UPDATE tasks SET due_at='2026-12-23T20:00'")
    clock.set(2026, 12, 23, 16, 59)
    telegram.look()
    assert post(bot) == []
    clock.set(2026, 12, 23, 17, 1)  # 20:01 в Москве
    telegram.look()
    telegram.look()
    messages = {chat: (text, link) for chat, text, link in post(bot)}
    assert "не успела, срок был до 20:00" in messages[1][0] and messages[1][1] == "?to=/app/points/1"
    assert "Срок вышел" in messages[2][0] and messages[2][1] == "?to=/my/audits/1" and len(bot) == 2
    telegram.look()
    assert post(bot) == []


def test_old_delays_stay_silent_after_connecting(clock, new_client, bot):
    owner = owner_of(new_client)
    audit(owner, no=(3,), send=True)
    write("UPDATE tasks SET due_at='2026-12-20T20:00'")
    connect(owner, 1)
    telegram.look()
    assert [text for _, text, _ in post(bot)] == ["Готово. Напишем сюда, когда пекарня пришлёт фото или не успеет к сроку"]


def test_long_list_is_cut(pair, bot):
    audit(pair[0], no=range(1, 9), send=True)
    [(_, text, _)] = post(bot)
    assert text.count("•") == 5 and text.endswith("и ещё 3")


# --- кому больше не пишем ---

def test_new_bakery_password_disconnects(pair, bot, new_client):
    owner, _ = pair
    owner.post("/app/points/1/password", data={"password": "bulka-s-9"})
    audit(owner, no=(3,), send=True)
    assert post(bot) == [] and new_client().post("/tg", data={"data": opened(2)}).url.path == "/enter"


def test_checker_changes_password_inside_telegram(pair, bot, new_client):
    """Этот Telegram остаётся, второй подключённый отпадает."""
    owner, _ = pair
    other = new_client()
    other.post("/login", data={"email": "a@example.com", "password": "anna-hleb-2"})
    connect(other, 3)
    owner.post("/app/me/password", data={"current": "anna-hleb-2", "password": "bulka-svezhaya-7"})
    assert [r["chat_id"] for r in rows("SELECT chat_id FROM telegrams ORDER BY chat_id")] == [1, 2]


def test_logout_disconnects_only_in_telegram(pair, new_client):
    shift_of(new_client).post("/logout")
    assert rows("SELECT * FROM telegrams WHERE chat_id=2")
    pair[1].post("/logout")
    assert not rows("SELECT * FROM telegrams WHERE chat_id=2")


def test_one_telegram_one_account(pair, bot, new_client):
    """С телефона пекарни вошёл проверяющий: сообщения пекарни сюда больше не идут."""
    owner, shift = pair
    shift.post("/logout")
    shift.post("/login", data={"email": "a@example.com", "password": "anna-hleb-2"})
    connect(shift, 2)
    post(bot)
    audit(owner, no=(3,), send=True)
    assert post(bot) == []


# --- сбои ---

@pytest.mark.parametrize("error, left", [(URLError("нет сети"), 1), (HTTPError("u", 502, "", {}, BytesIO()), 1), (HTTPError("u", 429, "", {}, BytesIO()), 1),
                                         (HTTPError("u", 403, "", {}, BytesIO(b"<html>Forbidden</html>")), 1), (says_no(403), 0)])
def test_failures(pair, bot, monkeypatch, error, left):
    """Telegram не отвечает: попробуем ещё. Человек остановил бота: не повторяем."""
    audit(pair[0], no=(3,), send=True)

    def broken(method, **data):
        raise error

    monkeypatch.setattr(telegram, "call", broken)
    telegram.deliver()
    assert one("SELECT COUNT(*) FROM notices WHERE sent_at IS NULL")[0] == left
    telegram.deliver()  # сразу второй раз не долбим
    monkeypatch.setattr(telegram, "call", lambda method, **data: bot.append(data))
    assert len(post(bot)) == left


def test_without_bot_nothing_changes(new_client):
    owner = owner_of(new_client)
    assert owner.get("/tg").status_code == owner.post("/tg").status_code == owner.get("/tg/connect").status_code == 404
    assert "Telegram" not in owner.get("/app").text and 'data-bot=""' in owner.get("/app/points/1").text


def test_offer_until_connected(new_client, bot):
    owner, shift = owner_of(new_client), shift_of(new_client)
    assert "https://t.me/bez_bot" in owner.get("/app").text and "https://t.me/bez_bot" in shift.get("/my").text
    connect(owner, 1)
    assert "https://t.me/bez_bot" not in owner.get("/app").text and "https://t.me/bez_bot" in owner.get("/app/points/1").text
