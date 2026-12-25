"""Заявки с сайта, воронка и страница с цифрами."""
import json
from datetime import timedelta

import pytest

from app import config, db, guard, market

from .test_flow import one, pass_audit, register, rows, today, write

GOOD = {"name": "Олег", "contact": "@oleg_hleb", "size": "3–10", "agree": "1", "source": "vk"}


@pytest.fixture
def site(new_client, monkeypatch):
    monkeypatch.setattr(config, "LEADS_OWNER", "Пекарев П. П., @pekarev")
    monkeypatch.setattr(config, "TG_BOT_TOKEN", "")
    return new_client()


def test_no_form_until_we_say_who_collects(new_client, monkeypatch):
    monkeypatch.setattr(config, "LEADS_OWNER", "")
    client = new_client()
    assert client.get("/request").status_code == client.get("/privacy").status_code == 404
    assert client.post("/request", data=GOOD).status_code == 404 and not rows("SELECT * FROM leads")


def test_privacy_tells_about_the_bot_only_when_there_is_one(site, monkeypatch):
    """Сообщения боту читает ИИ другой компании, об этом надо сказать."""
    monkeypatch.setattr(config, "TG_BOT_NAME", "")
    assert "пишете нашему боту" not in site.get("/privacy").text
    monkeypatch.setattr(config, "TG_BOT_NAME", "bez_kroshek_bot")
    assert "пишете нашему боту" in site.get("/privacy").text


def test_privacy_says_everything_we_must(site):
    """Кто отвечает, что храним и сколько, кто ещё это читает, где лежит и что человек может сделать."""
    page = site.get("/privacy").text
    for words in ("Кто отвечает", "Если оставили заявку", "с вашего согласия", f"Через {market.KEEP_DAYS} дней", "Если зарегистрировались", "Anthropic",
                  "в Нидерландах", "отозвать согласие"):
        assert words in page, words


def test_request_is_saved(site):
    assert "Пекарев П. П., @pekarev" in site.get("/privacy").text
    page = site.post("/request", data=GOOD)
    assert page.url.path == "/request/done" and "Заявка у нас" in page.text
    lead = rows("SELECT * FROM leads")[0]
    assert (lead["name"], lead["contact"], lead["size"], lead["source"], lead["sent_at"]) == ("Олег", "@oleg_hleb", "3–10", "vk", None)


@pytest.mark.parametrize("change, words", [
    ({"name": "  "}, "как к вам обращаться"), ({"contact": "позвоните"}, "Проверьте контакт"), ({"contact": "12345"}, "Проверьте контакт"),
    ({"size": "сто"}, "сколько у вас пекарен"), ({"agree": ""}, "Без согласия")])
def test_bad_request_keeps_what_was_typed(site, change, words):
    page = site.post("/request", data={k: v for k, v in (GOOD | change).items() if v})
    assert page.status_code == 400 and words in page.text and not rows("SELECT * FROM leads")
    if "contact" not in change:
        assert "@oleg_hleb" in page.text


@pytest.mark.parametrize("typed, saved", [
    ("https://t.me/oleg_hleb", "@oleg_hleb"), ("t.me/oleg_hleb/", "@oleg_hleb"), ("+7 (912) 345-67-89", "+79123456789"), ("8 912 345 67 89", "+79123456789"), ("912 345-67-89", "+79123456789"),
    ("+998 90 123-45-67", "+998901234567"), ("375291234567", "+375291234567"),
    (" oleg@hleb.ru ", "oleg@hleb.ru")])
def test_contact_forms(typed, saved):
    assert market.clean_contact(typed) == saved


def test_twice_is_one_request(site):
    site.post("/request", data=GOOD)
    site.post("/request", data=GOOD | {"name": "Олег Иванов"})
    assert [lead["name"] for lead in rows("SELECT * FROM leads")] == ["Олег Иванов"]


def test_robot_and_flood(site):
    assert site.post("/request", data=GOOD | {"site": "http://spam"}).url.path == "/request"
    assert not rows("SELECT * FROM leads")
    codes = [site.post("/request", data=GOOD | {"contact": f"+7912000{n:04}"}).status_code for n in range(12)]
    assert codes[0] == 200 and codes[-1] == 429 and one("SELECT COUNT(*) FROM leads")[0] == 10


def test_html_in_request_is_text(site, monkeypatch):
    monkeypatch.setattr(config, "NUMBERS_PASSWORD", "cifry-i-hleb")
    site.post("/request", data=GOOD | {"name": "<script>alert(1)</script>"})
    page = site.get("/numbers", auth=("я", "cifry-i-hleb")).text
    assert "&lt;script&gt;" in page and "<script>alert" not in page


def test_telegram_gets_each_request_once(site, monkeypatch):
    monkeypatch.setattr(config, "TG_BOT_TOKEN", "token")
    monkeypatch.setattr(config, "TG_CHAT_ID", "7")
    monkeypatch.setattr(market.bell, "set", lambda: None)  # шлём сами, без фонового потока
    sent, up = [], []

    class Answer:
        __enter__ = lambda self: self
        __exit__ = lambda *_: None
        read = lambda self: b"{}"

    def urlopen(request, timeout):
        if not up:
            raise OSError("нет связи")
        sent.append(json.loads(request.data))
        return Answer()

    monkeypatch.setattr(market.urllib.request, "urlopen", urlopen)
    site.post("/request", data=GOOD)
    with pytest.raises(OSError):
        market.deliver()
    assert rows("SELECT * FROM leads")[0]["sent_at"] is None  # не дошло, но не потерялось
    up.append(1)
    market.deliver()
    market.deliver()
    assert len(sent) == 1 and sent[0]["chat_id"] == "7" and "@oleg_hleb" in sent[0]["text"] and "vk" in sent[0]["text"]


def test_token_stays_out_of_the_log(monkeypatch, caplog):
    import threading
    stop = threading.Event()

    def fail():
        stop.set()
        raise OSError("https://api.telegram.org/bot123:SECRET/sendMessage")

    monkeypatch.setattr(market, "deliver", fail)
    monkeypatch.setattr(market.bell, "wait", lambda _: None)
    market.postman(stop)
    assert "не ушла" in caplog.text and "SECRET" not in caplog.text


def test_old_requests_are_erased(site):
    site.post("/request", data=GOOD)
    write("UPDATE leads SET created_at='2020-01-01T00:00:00+00:00'")
    site.post("/request", data=GOOD | {"contact": "@novaya_pekarnya"})
    market.deliver()
    assert [lead["contact"] for lead in rows("SELECT * FROM leads")] == ["@novaya_pekarnya"]


def test_steps_count_people_not_reloads(site):
    for _ in range(3):
        assert site.post("/step", data={"name": "open", "source": "VK"}).status_code == 204
    site.post("/step", data={"name": "form", "source": "vk"})
    site.post("/step", data={"name": "vzlom", "source": "vk"})
    assert {(r["source"], r["step"], r["people"]) for r in rows("SELECT * FROM steps")} == {("vk", "open", 1), ("vk", "form", 1)}


def test_own_people_are_not_counted(site):
    register(site)
    site.post("/step", data={"name": "open"})
    assert not rows("SELECT * FROM steps")


def test_marks_in_links_cannot_fill_the_base(site):
    con = db.connect()
    for n in range(100):
        market.step(con, "open", f"metka-{n}", f"10.0.0.{n}")
    market.step(con, "open", "<b>", "10.1.0.1")
    con.commit()
    assert one("SELECT COUNT(DISTINCT source) FROM steps")[0] <= market.SOURCES_PER_DAY + 1
    assert one("SELECT SUM(people) FROM steps")[0] == 101  # сами люди при этом не теряются


def test_numbers_need_a_password(site, monkeypatch):
    monkeypatch.setattr(config, "NUMBERS_PASSWORD", "")
    assert site.get("/numbers", auth=("я", "")).status_code == 404
    monkeypatch.setattr(config, "NUMBERS_PASSWORD", "cifry-i-hleb")
    assert site.get("/numbers").status_code == 401
    codes = [site.get("/numbers", auth=("я", f"mimo-{n}")).status_code for n in range(12)]
    assert codes[0] == 401 and codes[-1] == 429
    assert site.get("/numbers", auth=("я", "cifry-i-hleb")).status_code == 429  # перебор не узнает, что угадал


def test_numbers_show_the_whole_way(site, monkeypatch):
    monkeypatch.setattr(config, "NUMBERS_PASSWORD", "cifry-i-hleb")
    site.post("/step", data={"name": "open", "source": "vk"})
    site.post("/request", data=GOOD)
    register(site)
    con = db.connect()
    found = market.numbers(con)
    assert found["site"] == [("Открыли страницу", 1), ("Попробовали проверку", 0), ("Начали заполнять заявку", 0), ("Оставили заявку", 1)]
    assert found["work"][0] == ("Подключили сеть", 1)
    assert [(s["source"], s["people"], s["leads"]) for s in found["sources"]] == [("vk", 1, 1)]
    con.execute("UPDATE companies SET is_demo=1")
    assert market.numbers(con)["work"][0] == ("Подключили сеть", 0)
    page = site.get("/numbers", auth=("я", "cifry-i-hleb"))
    assert page.status_code == 200 and "@oleg_hleb" in page.text and page.headers["cache-control"] == "no-store"


def funnel() -> tuple[list[int], int]:
    con = db.connect()
    try:
        found = market.numbers(con)
        return [count for _, count in found["work"]], found["own"]
    finally:
        con.close()


def test_funnel_shows_every_step_of_a_new_network(new_client, picture, monkeypatch):
    """В базу «первый чек-лист» писался, а на странице с цифрами его забыли: между регистрацией и проверкой была дыра."""
    monkeypatch.setattr(config, "NUMBERS_PASSWORD", "cifry-i-hleb")
    client = new_client()
    client.post("/signup", data={"company": "Хлеб", "name": "Анна", "email": "a@example.com", "password": "anna-hleb-2"})
    assert funnel() == ([1, 0, 0, 0, 0], 0)
    client.post("/app/points", data={"name": "Лесная", "password": "smena-hleb-3", "start": "1"})
    assert funnel() == ([1, 0, 0, 0, 0], 0)
    client.post("/app/start/done")
    client.post("/app/start/done")  # второе нажатие
    assert funnel() == ([1, 1, 0, 0, 0], 0)  # готовый список сеть получила сама, своим его ещё не делала
    base = pass_audit(client, picture, today() - timedelta(days=5))
    client.post(base + "/finish")
    assert funnel() == ([1, 1, 1, 0, 0], 0)
    client.post(base + "/send")
    assert funnel() == ([1, 1, 1, 1, 0], 0)
    page = new_client().get("/numbers", auth=("я", "cifry-i-hleb")).text
    places = [page.index(title) for title in market.WORK.values()]
    assert places == sorted(places) and list(market.WORK)[:4] == ["signup", "first_template", "first_audit", "first_task"]


def test_draft_is_not_yet_a_checklist(new_client):
    """Черновик открыли и бросили: проверять по нему нельзя, шага воронки тоже нет."""
    client = new_client()
    client.post("/signup", data={"company": "Хлеб", "name": "Анна", "email": "a@example.com", "password": "anna-hleb-2"})
    client.post("/app/points", data={"name": "Лесная", "password": "smena-hleb-3"})
    client.post("/app/checklist/reset")
    assert one("SELECT COUNT(*) FROM templates WHERE status='draft'")[0] == 1 and funnel() == ([1, 0, 0, 0, 0], 0)
    client.post("/app/checklist/save")
    assert funnel() == ([1, 1, 0, 0, 0], 0)  # сохранили готовый как есть: чек-лист есть, но не свой


def test_own_checklist_is_the_one_people_changed(new_client):
    client = new_client()
    register(client)
    client.post("/app/checklist/reset")
    client.post("/app/checklist/save")
    assert funnel()[1] == 0  # нажали «Сохранить», ничего не поменяв
    client.post("/app/checklist/reset")
    client.post(f"/app/checklist/items/{one('SELECT MAX(id) FROM template_items')[0]}/delete")
    client.post("/app/checklist/save")
    assert funnel() == ([1, 1, 0, 0, 0], 1)


def test_empty_numbers_open(site, monkeypatch):
    monkeypatch.setattr(config, "NUMBERS_PASSWORD", "cifry-i-hleb")
    assert "Пока нет" in site.get("/numbers", auth=("я", "cifry-i-hleb")).text


def test_limits_are_cleared_between_tests():
    assert {guard.LEAD, guard.STEP, guard.STEP_ANY, guard.NUMBERS} <= set(guard.ALL)
