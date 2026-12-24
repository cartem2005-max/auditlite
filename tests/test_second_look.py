"""Что нашла проверка глазами клиента и под нагрузкой 24.12. Каждый тест падал до починки."""
import re
import threading
from datetime import date, datetime, timedelta

import pytest

from app import config, db, guard, market, service, task_rules
from helpers import audit, clock, fill, image, owner_of, quick_disk, quick_passwords, shift_of, start, upload  # noqa: F401
from test_flow import one, rows

LEAD = {"name": "Олег", "size": "3–10", "agree": "1"}
SCRIPT = {"X-Script": "1"}


@pytest.fixture
def visitor(new_client, monkeypatch):
    monkeypatch.setattr(config, "LEADS_OWNER", "Тест, test@example.com")
    return new_client()


# --- заявка ---

@pytest.mark.parametrize("typed", ["8 916 123-45-6", "+7 916 123 45 678", "0000000000", "9999999999", "123-456-78-90", "+7 9161234", "8916123456"])
def test_phone_with_a_wrong_number_of_digits_is_asked_again(visitor, typed):
    page = visitor.post("/request", data=LEAD | {"contact": typed})
    assert page.status_code == 400 and "Проверьте контакт" in page.text and not rows("SELECT * FROM leads")


def test_one_person_writes_the_number_differently(visitor):
    for typed in ("+7 916 555-44-33", "+79165554433", "8 (916) 555 44 33", "916 555 44 33"):
        assert visitor.post("/request", data=LEAD | {"contact": typed}).url.path == "/request/done"
    assert [lead["contact"] for lead in rows("SELECT * FROM leads")] == ["+79165554433"]


def test_after_the_request_person_sees_the_contact_and_can_fix_it(visitor):
    page = visitor.post("/request", data=LEAD | {"contact": "@oleg_hlep"})
    assert "@oleg_hlep" in page.text and 'href="/request"' in page.text and "Исправить" in page.text


def test_done_page_without_a_request_offers_to_leave_one(visitor):
    page = visitor.get("/request/done")
    assert page.url.path == "/request" and "Заявка у нас" not in page.text


def test_contact_on_the_done_page_is_text(visitor):
    visitor.cookies.set("left", "%3Cscript%3Ealert(1)%3C/script%3E")
    assert "<script>alert" not in visitor.get("/request/done").text


def test_requests_go_to_the_same_telegram_as_tasks(monkeypatch):
    """Проверка на поддельном Telegram не должна писать в настоящий чат."""
    seen = []

    class Answer:
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def read(self): return b"{}"

    monkeypatch.setattr(config, "TG_API", "http://127.0.0.1:1")
    monkeypatch.setattr(config, "TG_BOT_TOKEN", "1:test")
    monkeypatch.setattr(market.urllib.request, "urlopen", lambda request, timeout: seen.append(request.full_url) or Answer())
    market.tell({"name": "Олег", "contact": "@oleg", "size": "3–10", "source": ""})
    assert seen == ["http://127.0.0.1:1/bot1:test/sendMessage"]


# --- лендинг ---

@pytest.mark.parametrize("today", [date(2026, 12, 25), date(2026, 12, 29), date(2027, 1, 2), date(2027, 3, 1)])
def test_dates_on_the_landing_follow_the_calendar(new_client, monkeypatch, today):
    """«21.12.26, просрочены на 3 дня» верно один день в году."""
    monkeypatch.setattr(service, "local_now", lambda tz: datetime.combine(today, datetime.min.time()))
    page = new_client().get("/").text
    for text, shown in re.findall(r'data-text="[^"]*на (\d) д[^"]*"[^>]*><b>([\d.]+)</b>', page):
        assert shown == f"{today - timedelta(days=int(text)):%d.%m}"
    three = f"{today - timedelta(days=3):%d.%m.%y}"
    assert f"<strong>{three}</strong>" in page and page.count(f"ГОДЕН ДО {three}") == 7  # пять на экранах телефона, ещё две в пробе: карточка и фото «Было»
    assert set(re.findall(r">(\d\d\.\d\d)<", page)) == {f"{today + timedelta(days=n):%d.%m}" for n in (-4, -3, -2, -1, 0, 1, 2, 3, 21)}


def test_landing_shows_only_what_the_service_does(new_client):
    page = new_client().get("/").text
    assert "увидела" not in page and "Отправить в пекарню" not in page and "Создать задачу" in page
    assert '<span class="wait">75</span><span class="came">100</span>' in page  # приняли исправление, и балл вырос, как в сервисе


# --- фото и связь ---

def test_script_gets_the_next_address_and_the_message(new_client):
    """Форму с фото отправляет скрипт. Перейдёт он сам, поэтому сообщение не должно потеряться по дороге."""
    owner = owner_of(new_client)
    audit_id = start(owner)
    sent = owner.post(f"/app/audits/{audit_id}/1", data={"answer": "yes"}, headers=SCRIPT)
    assert sent.status_code == 200 and sent.headers["x-to"] == f"/app/audits/{audit_id}/2" and "location" not in sent.headers
    bad = owner.post(f"/app/audits/{audit_id}/2", data={"answer": "no"}, files=upload(b"ne foto"), headers=SCRIPT)
    assert "Это не похоже на фото" in owner.get(bad.headers["x-to"]).text


def test_script_of_a_person_who_was_logged_out(new_client):
    sent = new_client().post("/app/audits/1/1", data={"answer": "yes"}, headers=SCRIPT)
    assert sent.headers["x-to"] == "/login"


def test_too_many_photos_at_once(new_client, monkeypatch):
    """Сотня медленных загрузок съедала всю память, и сервис перезапускался."""
    owner = owner_of(new_client)
    audit_id = start(owner)
    big = image("PNG", (900, 900)) + b"0" * guard.FORM_BYTES
    monkeypatch.setattr(guard, "PATIENCE", 0)
    monkeypatch.setattr(guard.UPLOADS, "total", 0)
    page = owner.post(f"/app/audits/{audit_id}/1", data={"answer": "yes"}, files=upload(big))
    assert page.status_code == 503 and "слишком много фото" in page.text
    assert owner.post(f"/app/audits/{audit_id}/1", data={"answer": "yes"}).status_code == 200  # ответы без фото идут как обычно
    monkeypatch.setattr(guard.UPLOADS, "total", 16)
    owner.post(f"/app/audits/{audit_id}/1", data={"answer": "yes"}, files=upload(big))
    owner.post("/app/audits/999/1", data={"answer": "yes"}, files=upload(big))  # и после ошибки место освобождается
    assert one("SELECT COUNT(*) FROM photos")[0] == 1 and guard.UPLOADS.now == {}


def test_one_address_does_not_take_all_places():
    crowd = guard.Crowd(3, 2)
    assert [crowd.enter("a"), crowd.enter("a"), crowd.enter("a"), crowd.enter("b"), crowd.enter("c")] == [True, True, False, True, False]
    crowd.leave("a")
    assert crowd.enter("c") and crowd.now == {"a": 1, "b": 1, "c": 1}


def test_wrong_photo_of_a_question_can_be_removed(new_client, picture):
    owner = owner_of(new_client)
    audit_id = start(owner)
    here = f"/app/audits/{audit_id}/1"
    owner.post(here, data={"answer": "no", "comment": "Пыль"}, files=picture)
    remove = re.search(r'action="(/app/audits/\d+/1/photo/\d+/delete)"', owner.get(here).text)[1]
    page = owner.post(remove)
    assert page.url.path == here and "Убрать фото" not in page.text and not rows("SELECT * FROM photos")
    assert one("SELECT answer, comment FROM audit_items WHERE pos=1")[:] == ("no", "Пыль")


def test_photo_is_not_removed_while_the_check_is_being_finished(new_client):
    """Пункт требует фото. «Завершить» и «Убрать фото» в одну секунду давали закрытую проверку без снимка."""
    owner = owner_of(new_client)
    audit_id = start(owner)
    fill(audit_id)
    photo = one("SELECT p.id, i.pos FROM photos p JOIN audit_items i ON i.id=p.audit_item_id LIMIT 1")
    con = db.connect()
    service.finish_audit(con, audit_id)  # завершили, но ещё не записали
    late = threading.Thread(target=owner.post, args=(f"/app/audits/{audit_id}/{photo['pos']}/photo/{photo['id']}/delete",))
    late.start()
    late.join(.4)
    con.commit()
    con.close()
    late.join(10)
    assert rows("SELECT id FROM photos WHERE id=?", photo["id"]) and one("SELECT finished_at FROM audits")[0]


def test_busy_base_is_said_in_words(new_client, monkeypatch):
    client = new_client()
    real = db.sqlite3.connect
    monkeypatch.setattr(db.sqlite3, "connect", lambda *args, **kw: real(*args, **{**kw, "timeout": .05}))
    con = real(config.DATA_DIR / "app.db")
    con.execute("BEGIN IMMEDIATE")
    page = client.post("/signup", data={"company": "Хлеб", "name": "Анна", "email": "a@example.com", "password": "anna-hleb-2"})
    con.rollback()
    con.close()
    assert page.status_code == 503 and "много людей сразу" in page.text


def test_password_is_counted_before_the_base_is_taken(new_client, monkeypatch):
    """На тысяче регистраций люди ждали базу по десять секунд: пароль считался, пока она занята."""
    from app import security
    client, free = new_client(), []
    real = security.hashlib.scrypt

    def scrypt(*args, **kw):
        con = db.sqlite3.connect(config.DATA_DIR / "app.db", timeout=0)
        con.execute("BEGIN IMMEDIATE")
        con.rollback()
        con.close()
        free.append(True)
        return real(*args, **kw)

    monkeypatch.setattr(security.hashlib, "scrypt", scrypt)
    client.post("/signup", data={"company": "Хлеб", "name": "Анна", "email": "a@example.com", "password": "anna-hleb-2"})
    client.post("/app/points", data={"name": "Лесная", "password": "smena-hleb-3"})
    assert len(free) == 2 and one("SELECT COUNT(*) FROM users")[0] == 2


# --- возврат на переделку ---

def test_long_deadline_survives_the_return(clock, new_client, picture):
    """Ждём мастера до 10 января. Вернули фото, и срок сам становился завтрашним."""
    owner = owner_of(new_client)
    audit_id = start(owner)
    owner.post(f"/app/audits/{audit_id}/6", data={"answer": "no", "due_at": "2027-01-10T12:00"})
    con = db.connect()
    con.execute("UPDATE audit_items SET answer='na' WHERE answer IS NULL")
    con.commit()
    con.close()
    owner.post(f"/app/audits/{audit_id}/finish")
    owner.post(f"/app/audits/{audit_id}/send")
    shift_of(new_client).post("/my/tasks/1", files=picture)
    assert "Новый срок: 10.01, 12:00" in owner.get("/app/tasks/1").text
    owner.post("/app/tasks/1/reopen", data={"comment": "Не то фото"})
    assert one("SELECT due_at FROM tasks")[0] == "2027-01-10T12:00"


def test_new_deadline_is_said_before_the_return(clock, new_client, picture):
    owner = owner_of(new_client)
    audit(owner, no=(6,), send=True)
    shift_of(new_client).post("/my/tasks/1", files=picture)
    clock.set(2026, 12, 28, 9)
    assert "Новый срок: 29.12, 20:00" in owner.get("/app/tasks/1").text
    owner.post("/app/tasks/1/reopen", data={"comment": "Не то фото"})
    assert one("SELECT due_at FROM tasks")[0] == "2026-12-29T20:00"


def test_deadline_rule():
    now = datetime(2026, 12, 24, 12)
    assert task_rules.again(now, datetime(2026, 12, 24, 13), expired_product=False) == datetime(2026, 12, 25, 20)
    assert task_rules.again(now, datetime(2026, 12, 20, 13), expired_product=True) == datetime(2026, 12, 24, 20)


# --- без ключа ИИ не обещаем того, чего нет ---

def test_without_the_key_nothing_promises_ai(new_client):
    owner = owner_of(new_client)
    for path in ("/app/checklist", "/app/checklist/about", "/app/checklist/items/new", "/app/checklist/items/1"):
        assert "ИИ" not in owner.get(path).text, path


def test_entrance_does_not_depend_on_the_script(new_client):
    """Файл заставки не загрузился: через четыре секунды стили сами открывают страницу."""
    client = new_client()
    style = client.get("/static/intro.css").text
    assert ".playing:not(.warming, .shown) .land { animation: open" in style and ".playing:not(.warming, .shown) #intro { animation: gone" in style
