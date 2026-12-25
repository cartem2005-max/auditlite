"""Поломки, которые нашла вторая проверка 24.12. Каждый тест падал до починки."""
import http.client
import os
import re
import struct
import subprocess
import sys
from datetime import datetime, timedelta
from types import SimpleNamespace
from urllib.error import HTTPError

import anthropic
import httpx2 as httpx
import pytest
from fastapi.testclient import TestClient

from app import bakery, config, db, drafter, main, market, photos, reader, service, telegram
from helpers import audit, clock, fill, image, owner_of, quick_disk, quick_passwords, shift_of, start, upload  # noqa: F401
from test_ai_flow import at_date, fake_claude, reading  # noqa: F401
from test_flow import one, rows, write
from test_telegram import bot, connect, opened, pair, post  # noqa: F401

STORY = "Пекём сами, есть кофемашина и столики"


def soft(client) -> TestClient:
    """Тот же вход, но сбой сервиса виден как страница 500, а не как исключение в тесте."""
    other = TestClient(main.app, raise_server_exceptions=False)
    other.cookies = client.cookies
    return other


def words(page) -> str:
    text = re.sub(r"<(script|style|svg).*?</\1>", "", page.text, flags=re.S)
    return " ".join(re.sub(r"<[^>]+>", " ", text).split())


def demo(new_client, monkeypatch, login="anna@pekarni.test"):
    """Гость общей сети: пароль один на всех."""
    monkeypatch.setattr(config, "READY_PASSWORD", "pokaz-hleb-9")
    guest = new_client()
    guest.post("/login", data={"email": login, "password": "pokaz-hleb-9"})
    return guest


# --- данные уходят не туда или пропадают ---

def test_deleted_check_number_is_not_given_again(new_client):
    """Проверку удалили и начали в другой пекарне. Второй телефон со старой страницей пишет ответ в чужую проверку."""
    owner = owner_of(new_client)
    owner.post("/app/points", data={"name": "Мира", "password": "smena-hleb-3"})
    old = start(owner, point=1)
    owner.post(f"/app/audits/{old}/delete")
    start(owner, point=2)
    owner.post(f"/app/audits/{old}/1", data={"answer": "no", "comment": "В Лесной грязный пол"})
    assert not rows("SELECT * FROM audit_items WHERE comment<>''")


def test_deleted_question_number_is_not_given_again(new_client):
    """Старая вкладка с пунктом про кофемашину убирает пункт про доставку."""
    owner = owner_of(new_client)
    owner.post("/app/checklist/features/coffee", data={"has": "1"})
    old = one("SELECT id FROM template_items WHERE key='coffee'")[0]
    owner.post("/app/checklist/discard")
    owner.post("/app/checklist/features/delivery", data={"has": "1"})
    owner.post(f"/app/checklist/items/{old}/delete")
    assert one("SELECT 1 FROM template_items WHERE key='delivery'")


def test_refused_story_is_kept(new_client):
    """Перевод строки браузер считает за один знак, а присылает два: 1481 знак превращается в 1518, и рассказ стирается."""
    story = "\n".join(["Есть кофемашина и столики, пекём сами."] * 38)
    assert len(story) <= drafter.MAX_ABOUT  # браузер такой пропускает
    page = owner_of(new_client).post("/app/checklist/about", data={"about": story.replace("\n", "\r\n")})
    assert "Есть кофемашина" in page.text or "Слишком длинно" not in page.text


def test_marks_made_by_hand_survive_the_story(new_client, monkeypatch):
    owner = owner_of(new_client)
    owner.post("/app/checklist/features/delivery", data={"has": "1"})
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "x")
    monkeypatch.setattr(drafter, "ask", lambda about: drafter.Draft("ok", {"coffee": {"has": True, "quote": "есть кофемашина"}}, []))
    owner.post("/app/checklist/about", data={"about": "У нас есть кофемашина"})
    assert one("SELECT 1 FROM template_items WHERE key='delivery'")


def test_late_deadline_keeps_photo_and_comment(new_client, clock):
    """Пока писали и снимали, выбранный срок прошёл на минуту."""
    owner = owner_of(new_client)
    start(owner)
    page = owner.post("/app/audits/1/3", data={"answer": "no", "comment": "Цезарь вчерашний", "due_at": "2026-12-23T11:59"}, files=upload(image()))
    assert "уже прошёл" in page.text and "Цезарь вчерашний" in page.text and one("SELECT COUNT(*) FROM photos")[0] == 1


def test_photo_after_finish_is_explained(new_client):
    owner = owner_of(new_client)
    audit(owner, no=(1,))
    assert "уже завершена" in owner.post("/app/audits/1/2/photo", files=upload(image())).text


# --- «всё хорошо» там, где это не проверено ---

def test_second_product_without_a_date_does_not_pass(new_client, clock):
    """Сняли второй продукт, дату не ввели, вышли крестиком и нажали «Завершить»."""
    owner = owner_of(new_client)
    start(owner)
    fill(1)
    item = one("SELECT id FROM audit_items WHERE pos=7")[0]
    write("DELETE FROM photos WHERE audit_item_id=?", item)
    write("UPDATE audit_items SET answer=NULL WHERE id=?", item)
    owner.post("/app/audits/1/7/photo", files=upload(image()))
    owner.post("/app/audits/1/7/expiry", data={"product": "Молоко", "use_by": "2026-12-30"})
    owner.post("/app/audits/1/7/photo", files=upload(image()))
    assert owner.post("/app/audits/1/finish").url.path == "/app/audits/1/finish"


def test_yes_about_dates_needs_a_date(new_client, clock):
    """Дату убрали на одном телефоне, на другом осталась кнопка «Верно, дальше»."""
    owner = owner_of(new_client)
    start(owner)
    owner.post("/app/audits/1/4/photo", files=upload(image()))
    owner.post("/app/audits/1/4/expiry", data={"product": "Торт", "use_by": "2026-12-30"})
    owner.post("/app/audits/1/4/expiry/1/delete")
    owner.post("/app/audits/1/4", data={"answer": "yes"})
    assert one("SELECT answer FROM audit_items WHERE pos=4")[0] is None


def test_far_deadline_is_refused(new_client, clock):
    """Промахнулись годом: 2062 вместо 2026. Год на экранах не виден, просроченной задача не станет никогда."""
    owner = owner_of(new_client)
    start(owner)
    owner.post("/app/audits/1/1", data={"answer": "no", "due_at": "2062-12-25T20:00"})
    assert (one("SELECT due_at FROM audit_items WHERE pos=1")[0] or "")[:4] != "2062"


def test_skipped_questions_are_visible_in_the_result(new_client):
    """19 раз «Здесь этого нет» и одно «Да» дают 100 из 100 без единого слова о пропущенном."""
    owner = owner_of(new_client)
    audit(owner, na=range(2, 21))
    assert "Проверили 1 из 20 пунктов" in words(owner.get("/app/audits/1/result"))


# --- страница 500 ---

@pytest.mark.parametrize("day, printed", [("2026-25-12", "25.12.2026"), ("25-12", "25.12")])
def test_ai_swaps_day_and_month(day, printed):
    assert reader.to_result(reading(status="found", raw_text=printed, use_by_date=day)).status == "unreadable"


def test_swapped_date_is_not_an_error_page(at_date, monkeypatch):
    owner, _, _ = at_date
    fake_claude(monkeypatch, SimpleNamespace(stop_reason="end_turn", usage=SimpleNamespace(input_tokens=1, output_tokens=1),
                                             parsed_output=reading(status="found", raw_text="25.12.2026", use_by_date="2026-25-12")))
    assert soft(owner).post("/app/audits/1/4/read").status_code == 200


def test_strange_ai_answer_does_not_lose_the_story(new_client, monkeypatch):
    owner = owner_of(new_client)
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "x")
    fake_claude(monkeypatch, anthropic.APIResponseValidationError(httpx.Response(200, request=httpx.Request("POST", "http://x")), None))
    assert soft(owner).post("/app/checklist/about", data={"about": STORY}).status_code == 200
    assert STORY in owner.get("/app/checklist/about").text


@pytest.mark.parametrize("entry", [struct.pack("<HHIf", 0x010F, 11, 1, 1.5), struct.pack("<HHI4s", 0x0100, 2, 4, b"300\0"),
                                   struct.pack("<HHIf", 0x0128, 11, 1, 2.0)], ids=["марка числом", "ширина буквами", "единица дробью"])
def test_photo_with_strange_marks_inside_is_taken(entry):
    """Повёрнутое фото, в подписи которого телефон или редактор записал поле не тем типом."""
    turn = struct.pack("<HHIHH", 0x0112, 3, 1, 6, 0)
    marks = b"Exif\0\0II*\0\x08\0\0\0" + struct.pack("<H", 2) + b"".join(sorted((entry, turn))) + b"\0\0\0\0"
    assert photos._small(image(exif=marks)).size in ((40, 60), (60, 40))


def test_check_deleted_while_answer_with_photo_flies(new_client, monkeypatch):
    owner = owner_of(new_client)
    start(owner)
    real = photos._small
    monkeypatch.setattr(photos, "_small", lambda data: soft(owner).post("/app/audits/1/delete") and real(data))
    assert soft(owner).post("/app/audits/1/3", data={"answer": "no"}, files=upload(image())).status_code < 500


def test_two_phones_delete_one_check(new_client, monkeypatch):
    owner, real, first = owner_of(new_client), service.lock, []
    start(owner)

    def lock(con):
        if not first:  # второй телефон успел раньше
            first.append(1)
            soft(owner).post("/app/audits/1/delete")
        real(con)

    monkeypatch.setattr(service, "lock", lock)
    assert soft(owner).post("/app/audits/1/delete").status_code < 500


def test_photo_gone_from_disk_is_404(new_client):
    owner = owner_of(new_client)
    start(owner)
    owner.post("/app/audits/1/2/photo", files=upload(image()))
    name = one("SELECT filename FROM photos")[0]
    (config.DATA_DIR / "photos" / name).unlink()
    assert soft(owner).get(f"/photo/{name}").status_code == 404


# --- Telegram ---

def test_cut_answer_is_not_repeated_forever(pair, bot, monkeypatch):
    """Telegram сообщение принял, а его ответ оборвался. Сейчас то же самое уходит каждые три секунды."""
    audit(pair[0], no=(3,), send=True)
    calls = []

    def cut(method, **data):
        calls.append(data["text"])
        raise http.client.IncompleteRead(b"{", 10)

    monkeypatch.setattr(telegram, "call", cut)
    for _ in range(5):
        try:
            telegram.deliver()
        except http.client.HTTPException:
            pass  # так же ошибку глотает postman
    assert len(calls) == 1


@pytest.mark.parametrize("code", [401, 404])
def test_wrong_token_does_not_lose_messages(pair, bot, monkeypatch, code):
    """Токен сменили или вписали с опечаткой: сообщения должны дождаться верного."""
    audit(pair[0], no=(3,), send=True)

    def refused(method, **data):
        raise HTTPError("x", code, "no", {}, None)

    monkeypatch.setattr(telegram, "call", refused)
    telegram.deliver()
    assert one("SELECT sent_at FROM notices WHERE key='sent-1'")[0] is None


def test_all_accepted_is_not_said_after_a_return(pair, bot, picture):
    """Приняли последнее замечание и тут же вернули: сообщение «Все замечания приняты» уже неправда."""
    owner, shift = pair
    audit(owner, no=(3,), send=True)
    shift.post("/my/tasks/1", files=picture)
    post(bot)
    owner.post("/app/tasks/1/accept")
    owner.post("/app/tasks/1/reopen", data={"comment": "Не то"})
    texts = [text for _, text, _ in post(bot)]
    assert any("Замечание вернули" in text for text in texts) and not any("приняты" in text for text in texts)


def test_inspector_sees_own_words_next_to_the_fix(pair, picture):
    """Фото нарушения не было: без своего комментария не вспомнить, что именно просили исправить."""
    owner, shift = pair
    audit(owner, no=(3,), send=True)
    write("UPDATE tasks SET details='Крошки под столом'")
    shift.post("/my/tasks/1", files=picture)
    page = owner.get("/app/tasks/1").text
    assert "Исправлено?" in page and "Крошки под столом" in page


def test_second_phone_of_the_shift_is_offered_the_bot(new_client, bot):
    owner_of(new_client)
    first, second = shift_of(new_client), shift_of(new_client)
    connect(first, 1)
    assert "Сообщения в Telegram" in second.get("/my").text


# --- общая сеть для показа ---


def test_ready_network_stays_presentable(new_client, clock, monkeypatch):
    """Через два дня после запуска красными становятся четыре пекарни из пяти."""
    class Now(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.utc.astimezone(tz) if tz else clock.utc.replace(tzinfo=None)

    monkeypatch.setattr(bakery, "datetime", Now)
    demo(new_client, monkeypatch)
    for days in (2, 1, 30):
        clock.utc += timedelta(days=days)
        bakery.keep_fresh()  # на сервере само, раз в час
        con = db.connect()
        bad = [p["name"] for p in service.summary(con, 1) if p["level"] == "bad"]
        con.close()
        assert len(bad) <= 2


def test_ready_network_keeps_what_people_did(new_client, clock, monkeypatch):
    """Свою проверку, возврат и чужие сети сдвиг сроков не трогает."""
    guest = demo(new_client, monkeypatch)
    mine = audit(guest, no=(1,), point=5, send=True)
    own = owner_of(new_client)
    other = audit(own, no=(1,), point=6, template=2, send=True)
    write("UPDATE audits SET started_at='2026-12-23T08:40:00+00:00' WHERE id=?", mine)  # часы в тесте стоят, а живой человек ходит минут двадцать
    write("UPDATE tasks SET return_comment='Ещё раз' WHERE id=(SELECT id FROM task_list WHERE status='open' AND audit_id NOT IN (?,?) LIMIT 1)", mine, other)
    kept = "SELECT id, due_at FROM task_list WHERE audit_id IN (?,?) OR return_comment<>'' OR status<>'open' ORDER BY id"
    before = [tuple(r) for r in rows(kept, mine, other)]
    clock.utc += timedelta(days=9)
    bakery.keep_fresh()
    assert len(before) > 3 and [tuple(r) for r in rows(kept, mine, other)] == before


# --- сайт, заявка, цифры ---

def test_error_page_leads_back_into_the_service(new_client, monkeypatch):
    """Вошедший человек нажал «На главную» и попал на рекламу, где входа нет."""
    monkeypatch.setattr(config, "LEADS_OWNER", "Имя, @kontakt")
    owner = owner_of(new_client)
    button = re.search(r'<a class="btn" href="([^"]+)"', owner.get("/app/audits/999/1").text)[1]
    assert re.search(r'href="/(app|my|enter|login)', owner.get(button).text) or owner.get(button).url.path == "/app"


@pytest.mark.parametrize("typed", ["\u202a+7 900 123-45-67\u202c", "\u2068+79001234567\u2069", "+7 900 123\u201145\u201167"])
def test_phone_copied_from_contacts_is_taken(typed):
    """Телефон из контактов копируется с невидимыми знаками направления, а дефис бывает неразрывный."""
    assert re.sub(r"\D", "", market.clean_contact(typed)) == "79001234567"


def test_unsent_task_is_not_counted_as_sent(new_client):
    audit(owner_of(new_client), no=(3,))
    con = db.connect()
    work = dict(market.numbers(con)["work"])
    con.close()
    assert work["Отправили первую задачу"] == 0


def test_password_window_says_its_encoding(new_client, monkeypatch):
    """«Отмена» в окне пароля: браузеру не сказали, что это русский текст в UTF-8."""
    monkeypatch.setattr(config, "NUMBERS_PASSWORD", "cifry")
    assert "utf-8" in new_client().get("/numbers").headers.get("content-type", "").lower()


def test_mark_in_the_link_survives_the_slash(tmp_path):
    """/audit?from=vk ведёт на /audit/, а метка по дороге теряется."""
    code = ("from fastapi.testclient import TestClient; from app import main; "
            "print(TestClient(main.app).get('/audit?from=vk', follow_redirects=False).headers['location'])")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                          env={**os.environ, "BASE_PATH": "/audit", "DATA_DIR": str(tmp_path), "ANTHROPIC_API_KEY": ""})
    assert "from=vk" in done.stdout
