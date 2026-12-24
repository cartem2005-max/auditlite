"""Сторож бота внутри сервиса: людям отвечает n8n, и если он упал, об этом должен написать кто-то другой."""
import http.client
import time
from io import BytesIO
from urllib.error import HTTPError, URLError

import pytest

from app import config, telegram
from helpers import audit, clock, owner_of, quick_disk, quick_passwords, shift_of  # noqa: F401
from test_flow import one, write
from test_telegram import bot, connect, pair, says_no  # noqa: F401

GOOD = {"url": "https://n8n.test/webhook/x", "pending_update_count": 0}


@pytest.fixture
def world(new_client, bot, monkeypatch):
    """Telegram, который отвечает то, что ему сказали. Возвращает, что написали владельцу."""
    new_client()
    monkeypatch.setattr(telegram, "state", telegram.State())
    monkeypatch.setattr(config, "TG_CHAT_ID", "500")
    said, now = [], {"info": GOOD}

    def call(method, **data):
        if method == "getWebhookInfo":
            if isinstance(now["info"], Exception):
                raise now["info"]
            return {"ok": True, "result": now["info"]}
        said.append((data["chat_id"], data["text"]))

    monkeypatch.setattr(telegram, "call", call)
    return now, said


def fresh_error(**more):
    return {**GOOD, "last_error_date": int(time.time()) - 60, "last_error_message": "Wrong response: 404", **more}


@pytest.mark.parametrize("info, words", [
    ({"url": "", "pending_update_count": 3}, "не подключён к n8n"),
    (fresh_error(pending_update_count=2), "не доходят до n8n, ждут: 2"),
    (HTTPError("https://api/bot42:TEST/x", 401, "no", {}, None), "не принимает токен"),
    (HTTPError("https://api/bot42:TEST/x", 404, "no", {}, None), "не принимает токен"),
    (HTTPError("https://api/bot42:TEST/x", 502, "no", {}, None), "ошибкой 502"),
    (URLError("bot42:TEST"), "не отвечает"), (TimeoutError(), "не отвечает"),
    (http.client.IncompleteRead(b"{", 5), "не отвечает"), (ValueError("not json"), "не отвечает")])
def test_trouble_is_named_without_secrets(world, new_client, info, words):
    now, _ = world
    now["info"] = info
    telegram.watch()
    health = new_client().get("/health").json()
    assert health["status"] == "ok" and words in health["telegram"]
    assert "42" not in health["telegram"] and "http" not in health["telegram"]


@pytest.mark.parametrize("info", [GOOD, fresh_error(), {**GOOD, "pending_update_count": 4},
                                  {**fresh_error(pending_update_count=1), "last_error_date": int(time.time()) - 7200}])
def test_small_things_are_not_trouble(world, new_client, info):
    """Старая ошибка, пустая очередь или сообщение, которое пришло прямо сейчас."""
    now, said = world
    now["info"] = info
    for _ in range(3):
        telegram.watch()
    assert not said and new_client().get("/health").json()["telegram"] == "ok"


def test_owner_hears_once_and_again_when_fixed(world):
    now, said = world
    now["info"] = {"url": ""}
    telegram.watch()
    assert not said  # один промах ещё не поломка
    for _ in range(4):
        telegram.watch()
    assert len(said) == 1 and said[0][0] == "500" and "сломался" in said[0][1]
    now["info"] = GOOD
    for _ in range(3):
        telegram.watch()
    assert len(said) == 2 and "снова работает" in said[1][1]


def test_one_miss_is_silent(world):
    now, said = world
    for info in (URLError("x"), GOOD, URLError("x"), GOOD):
        now["info"] = info
        telegram.watch()
    assert not said


def test_nobody_to_tell_is_not_an_error(world, monkeypatch):
    now, said = world
    monkeypatch.setattr(config, "TG_CHAT_ID", "")
    now["info"] = {"url": ""}
    for _ in range(3):
        telegram.watch()
    assert not said and telegram.state.told


def test_stuck_messages_are_seen(world, new_client):
    owner_of(new_client)
    shift = shift_of(new_client)
    connect(shift, 2)
    telegram.watch()
    assert not telegram.state.trouble  # приветствие только что встало в очередь
    write("UPDATE notices SET created_at='2026-01-01T00:00:00+00:00'")
    telegram.watch()
    assert "не отправляются сообщения о задачах: 1" in telegram.state.trouble


def test_health_without_a_bot_says_nothing_about_it(new_client):
    assert new_client().get("/health").json() == {"status": "ok"}


@pytest.mark.parametrize("code, kept", [(400, False), (401, True), (404, True), (409, True), (429, True), (500, True)])
def test_only_a_refusal_of_the_person_drops_the_message(pair, bot, monkeypatch, code, kept):
    audit(pair[0], no=(3,), send=True)

    def refused(method, **data):
        raise says_no(code, "no")

    monkeypatch.setattr(telegram, "call", refused)
    telegram.deliver()
    assert (one("SELECT sent_at FROM notices WHERE key='sent-1'")[0] is None) == kept
    assert one("SELECT COUNT(*) FROM telegrams WHERE chat_id=2")[0] == 1


@pytest.mark.parametrize("code", [400, 403])
@pytest.mark.parametrize("body", [None, b"<html>Forbidden</html>", b"", b"[]", b"403", b'{"error":"denied"}', b'{"ok":true}'])
def test_proxy_on_the_way_does_not_unlink_the_bakery(pair, bot, monkeypatch, code, body):
    """403 ответил не Telegram, а прокси по дороге: пекарня остаётся с ботом, сообщение уйдёт через минуту."""
    audit(pair[0], no=(3,), send=True)

    def stopped_on_the_way(method, **data):
        raise HTTPError("x", code, "Forbidden", {}, None if body is None else BytesIO(body))

    monkeypatch.setattr(telegram, "call", stopped_on_the_way)
    telegram.deliver()
    assert one("SELECT COUNT(*) FROM telegrams WHERE chat_id=2")[0] == 1
    assert one("SELECT sent_at FROM notices WHERE key='sent-1'")[0] is None


def test_bot_stopped_by_the_person_is_unlinked(pair, bot, monkeypatch):
    """Раньше сообщение считалось отправленным, а пекарня ничего не получала и об этом никто не знал."""
    audit(pair[0], no=(3,), send=True)

    def stopped(method, **data):
        raise says_no(403)

    monkeypatch.setattr(telegram, "call", stopped)
    assert "https://t.me/" not in pair[1].get("/my").text
    telegram.deliver()
    assert one("SELECT COUNT(*) FROM telegrams WHERE chat_id=2")[0] == one("SELECT COUNT(*) FROM notices WHERE chat_id=2 AND sent_at IS NULL")[0] == 0
    assert "https://t.me/" in pair[1].get("/my").text  # снова предлагаем подключить
