"""Бот в длинных историях: что приходит, кому, сколько раз и в каком порядке. Настоящего Telegram здесь нет."""
from urllib.error import HTTPError, URLError
from urllib.parse import unquote

import pytest

from app import config, telegram
from helpers import audit, clock, quick_disk, quick_passwords  # noqa: F401
from stories import no_background, invariants, login, network, tasks  # noqa: F401
from test_flow import rows, write
from test_telegram import bot, connect, opened, pair, post  # noqa: F401


def inbox(sent, chat):
    return [text for to, text, _ in sent if to == chat]


def queue():
    return [(r["chat_id"], r["key"]) for r in rows("SELECT chat_id, key FROM notices WHERE sent_at IS NULL ORDER BY id")]


def test_bakery_lives_only_in_the_bot(new_client, bot, picture):
    """Пекарня ни разу не открывала сайт: всё через кнопки в сообщениях, пароль только в первый раз."""
    owner = network(new_client, "Лесная")
    first = new_client()
    assert first.post("/tg", data={"data": opened(2)}).url.path == "/enter"
    first.post("/login", data={"email": "Лесная", "password": "smena-hleb-3"})
    first.post("/tg/connect")
    assert "Новые замечания" in post(bot)[0][1]

    def press(link):
        phone = new_client()  # Telegram каждый раз открывает чистое окно
        page = phone.post("/tg", data={"data": opened(2), "to": unquote(link.removeprefix("?to="))})
        assert page.status_code == 200 and page.url.path.startswith("/my")
        return phone, page

    audit(owner, no=(6, 11), send=True)
    [(_, _, link)] = post(bot)
    phone, page = press(link)
    assert "Замечаний: 2" in page.text
    for task in tasks():
        phone.post(f"/my/tasks/{task['id']}", files=picture)
    post(bot)
    owner.post("/app/tasks/1/reopen", data={"comment": "не то"})
    [(_, _, link)] = post(bot)
    phone, page = press(link)
    assert "не то" in page.text
    phone.post("/my/tasks/1", files=picture)
    for task in tasks():
        owner.post(f"/app/tasks/{task['id']}/accept")
    [(chat, text, link)] = post(bot)
    assert chat == 2 and "Все замечания приняты" in text
    assert "Всё принято" in press(link)[1].text
    invariants()


def test_whole_story_arrives_in_order_and_once(pair, bot, picture):
    owner, shift = pair
    log = []

    def step():
        log.extend((chat, text.split("\n")[0]) for chat, text, _ in post(bot))
        telegram.deliver()
        assert post(bot) == []  # второй раз то же не уходит

    audit(owner, no=(6,), send=True)
    step()
    shift.post("/my/tasks/1", files=picture)
    step()
    shift.post("/my/tasks/1", files=picture)  # переснял
    step()
    owner.post("/app/tasks/1/reopen", data={"comment": "раз"})
    step()
    shift.post("/my/tasks/1", files=picture)
    step()
    owner.post("/app/tasks/1/reopen", data={"comment": "два"})
    step()
    shift.post("/my/tasks/1", files=picture)
    step()
    owner.post("/app/tasks/1/accept")
    owner.post("/app/tasks/1/accept")
    step()
    back = (2, "Лесная. Замечание вернули")
    photo = (1, "Лесная прислала фото, посмотрите")
    assert log == [(2, "Лесная. После проверки 1 замечание"), photo, back, photo, back, photo, (2, "Лесная. Все замечания приняты")]


def test_two_networks_two_bakeries_nothing_crosses(new_client, bot, picture):
    mine = network(new_client, "Лесная", "Мира")
    theirs = network(new_client, "Садовая", email="b@example.com")
    connect(mine, 1)
    connect(theirs, 4)
    shifts = {}
    for chat, name in ((2, "lesnaya"), (3, "mira"), (5, "sadovaya")):
        shifts[chat] = login(new_client, name)
        connect(shifts[chat], chat)
    post(bot)
    audit(mine, no=(6,), point=1, send=True)
    assert [m[0] for m in post(bot)] == [2]
    shifts[2].post("/my/tasks/1", files=picture)
    assert [m[0] for m in post(bot)] == [1]
    audit(theirs, no=(6,), point=3, send=True, template=2)
    assert [m[0] for m in post(bot)] == [5]
    shifts[5].post("/my/tasks/2", files=picture)
    assert [m[0] for m in post(bot)] == [4]
    mine.post("/app/tasks/1/accept")
    assert [m[0] for m in post(bot)] == [2]
    theirs.post("/app/tasks/1/reopen", data={"comment": "чужое"})  # чужую задачу не вернуть
    assert post(bot) == [] and tasks()[0]["status"] == "closed"


def test_two_phones_of_one_shift(pair, bot, new_client):
    owner, _ = pair
    other = login(new_client, "lesnaya")
    connect(other, 3)
    post(bot)
    audit(owner, no=(6,), send=True)
    assert sorted(m[0] for m in post(bot)) == [2, 3]
    other.post("/logout")
    audit(owner, no=(6,), send=True)
    assert [m[0] for m in post(bot)] == [2]


@pytest.mark.parametrize("how", ["вышел", "сменили пароль"])
def test_unsent_message_dies_with_the_connection(pair, bot, how):
    owner, shift = pair
    audit(owner, no=(6,), send=True)
    assert queue() == [(2, "sent-1")]
    if how == "вышел":
        shift.post("/logout")
    else:
        owner.post("/app/points/1/password", data={"password": "novaya-bulka-5"})
    assert post(bot) == []


def test_reconnected_bakery_gets_nothing_old(pair, bot, new_client):
    owner, shift = pair
    shift.post("/logout")
    audit(owner, no=(6,), send=True)
    again = login(new_client, "lesnaya")
    connect(again, 2)
    assert [t.split(".")[0] for t in inbox(post(bot), 2)] == ["Готово"]
    audit(owner, no=(11,), send=True)
    assert "После проверки 1" in inbox(post(bot), 2)[0]


def test_phone_passes_from_bakery_to_checker(pair, bot, new_client):
    """Управляющий подключил в том же Telegram свой вход: замечания пекарни туда больше не идут."""
    owner, shift = pair
    shift.post("/logout")
    owner.post("/logout")
    boss = new_client()
    boss.post("/login", data={"email": "a@example.com", "password": "anna-hleb-2"})
    connect(boss, 2)
    post(bot)
    audit(boss, no=(6,), send=True)
    assert post(bot) == []


def test_two_checks_two_messages(pair, bot):
    owner, _ = pair
    audit(owner, no=(6,), send=True)
    audit(owner, no=(6, 11), send=True)
    messages = post(bot)
    assert [link for _, _, link in messages] == ["?to=/my/tasks/1", "?to=/my/audits/2"]


def test_returned_twice_before_telegram_woke_up(pair, bot, picture):
    owner, shift = pair
    audit(owner, no=(6,), send=True)
    post(bot)
    for reason in ("первая причина", "вторая причина"):
        shift.post("/my/tasks/1", files=picture)
        owner.post("/app/tasks/1/reopen", data={"comment": reason})
    [(chat, text, _)] = post(bot)
    assert chat == 2 and "вторая причина" in text and "первая причина" not in text


def test_telegram_is_down_and_then_up(pair, bot, monkeypatch):
    owner, _ = pair
    audit(owner, no=(6,), send=True)

    def down(method, **data):
        raise URLError("нет сети")

    working = telegram.call
    monkeypatch.setattr(telegram, "call", down)
    for _ in range(3):
        post(bot)
    assert queue() == [(2, "sent-1")]
    monkeypatch.setattr(telegram, "call", working)
    assert len(post(bot)) == 1 and post(bot) == []


def test_bakery_blocked_the_bot(pair, bot, monkeypatch, picture, new_client):
    owner, shift = pair
    working = telegram.call

    def blocked(method, **data):
        if data["chat_id"] == 2:
            raise HTTPError("u", 403, "blocked", {}, None)
        working(method, **data)

    monkeypatch.setattr(telegram, "call", blocked)
    audit(owner, no=(6,), send=True)
    post(bot)
    assert queue() == []
    shift.post("/my/tasks/1", files=picture)
    assert [m[0] for m in post(bot)] == [1]


def test_accepted_and_returned_before_delivery(pair, bot, picture):
    """Принял всё по ошибке и сразу вернул, пока сообщение ещё не ушло: «всё принято» слать уже нельзя."""
    owner, shift = pair
    audit(owner, no=(6,), send=True)
    post(bot)
    shift.post("/my/tasks/1", files=picture)
    owner.post("/app/tasks/1/accept")
    owner.post("/app/tasks/1/reopen", data={"comment": "рано принял"})
    texts = inbox(post(bot), 2)
    assert not any("Все замечания приняты" in t for t in texts), texts


def test_nothing_before_sending_and_nothing_for_a_clean_check(pair, bot):
    owner, _ = pair
    audit(owner)
    owner.post("/app/audits/1/send")
    audit(owner, no=(6,))
    assert post(bot) == []


def test_renamed_bakery_is_called_by_the_new_name(pair, bot):
    owner, _ = pair
    owner.post("/app/points/1/name", data={"name": "Лесная, 40"})
    audit(owner, no=(6,), send=True)
    assert post(bot)[0][1].startswith("Лесная, 40. ")


def test_silence_day_by_day(clock, pair, bot):
    """Пекарня молчит неделю: о просрочке пишем один раз, а не каждый день."""
    owner, _ = pair
    audit(owner, no=(6,), send=True)
    post(bot)
    got = []
    for day in range(23, 31):
        for hour in (9, 18):
            clock.set(2026, 12, day, hour)
            telegram.look()
            got += [(day, chat) for chat, _, _ in post(bot)]
    assert sorted(got) == [(26, 1), (26, 2)]


def test_button_path_from_a_message_survives_first_password(new_client, bot):
    """Нажал «Открыть» в сообщении, а пароль ещё не вводил в этом окне: после входа попадает куда шёл."""
    owner = network(new_client, "Лесная")
    audit(owner, no=(6,), send=True)
    phone = new_client()
    phone.post("/tg", data={"data": opened(9), "to": "/my/tasks/1"})
    phone.post("/login", data={"email": "lesnaya", "password": "smena-hleb-3"})
    assert phone.post("/tg/connect").url.path == "/my/tasks/1"
