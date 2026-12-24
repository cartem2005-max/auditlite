"""Лендинг: ведёт куда надо и не обещает того, чего нет в сервисе."""
import re
from datetime import datetime

from app import catalog, config, market, service

from .test_flow import register
from .test_market import GOOD, site  # noqa: F401


def test_site_leads_to_request_and_to_the_service(site):  # noqa: F811
    """Telegram есть не у всех: войти и зарегистрироваться можно прямо с сайта."""
    page = site.get("/").text
    assert 'href="/enter">Войти</a>' in page and 'href="/signup">Зарегистрироваться</a>' in page
    assert 'href="/privacy"' in site.get("/signup").text and 'href="/privacy"' not in site.get("/login").text
    assert 'action="/request"' in page and 'href="/privacy"' in page and not re.search(r"\bдемо", page, re.I)
    assert site.post("/request", data=GOOD).url.path == "/request/done"


def test_site_without_form_offers_to_start(new_client, monkeypatch):
    """Некому собирать заявки: формы нет, но дорога в сервис есть."""
    monkeypatch.setattr(config, "LEADS_OWNER", "")
    page = new_client().get("/").text
    assert 'action="/request"' not in page and "/privacy" not in page and 'href="/signup"' in page


def test_bot_button_only_when_there_is_a_bot(new_client, monkeypatch):
    client = new_client()
    monkeypatch.setattr(config, "LEADS_OWNER", "Пекарев П. П., @pekarev")
    monkeypatch.setattr(config, "TG_BOT_NAME", "")
    assert "t.me/" not in client.get("/").text
    monkeypatch.setattr(config, "TG_BOT_NAME", "bez_kroshek_bot")
    monkeypatch.setattr(config, "LEADS_OWNER", "")  # страницы о данных нет, звать в бота рано
    assert "t.me/" not in client.get("/").text
    monkeypatch.setattr(config, "LEADS_OWNER", "Пекарев П. П., @pekarev")
    assert 'href="https://t.me/bez_kroshek_bot"' in client.get("/").text


def test_quiz_is_the_real_checklist(new_client):
    """Вопросы, цена и задачи на лендинге берутся из базы сервиса, а сроки совпадают с его правилами."""
    page = new_client().get("/").text
    for item, due in market.QUIZ:
        assert item in catalog.BASE and item.question in page and f'data-cost="{item.points}"' in page and item.task in page
        # опасное без просрочки сервис ставит на завтра, такого срока на лендинге нет
        assert due == ("сегодня до 20:00" if item.kind == "expiry" else "за три дня") and (item.kind == "expiry" or item.points != catalog.DANGER)
    assert f'data-base="{len(catalog.BASE)}"' in page
    shown = set(re.findall(r'data-of="(\w+)"', page))
    assert shown == {feature.key for feature, _ in market.FEATURES}


def test_quiz_always_ends_with_a_finding(new_client):
    """Просрочка в пробе настоящая: срок на пачке уже вышел, и его же показывает сервис."""
    page = new_client().get("/").text
    printed, read = re.search(r"ГОДЕН ДО (\d\d\.\d\d\.\d\d)</text></svg><i", page), re.search(r"Сервис прочитал срок</p><strong>([\d.]+)<", page)
    assert printed and read and printed[1] == read[1]
    assert (service.local_now("Europe/Moscow").date() - datetime.strptime(read[1], "%d.%m.%y").date()).days == 3 and "Просрочены на 3 дня" in page
    assert [due for item, due in market.QUIZ if item.kind == "expiry"] == ["сегодня до 20:00"]


def test_pictures_exist(new_client):
    client = new_client()
    links = set(re.findall(r'src="(/static/pics/[^"]+)"', client.get("/").text))
    assert len(links) > 6 and all(client.get(link).status_code == 200 for link in links)


def test_exit_leads_to_entrance(new_client):
    client = new_client()
    register(client)
    assert client.post("/logout").url.path == "/enter"


def test_bot_pictures_exist(new_client):
    """На эти картинки ссылается бот в n8n. Из кода сервиса их никто не зовёт, поэтому удалить их легко, а заметит это только человек в чате."""
    client = new_client()
    for guide, steps in {"signup": 4, "check": 6, "fix": 3, "accept": 2}.items():
        for step in range(1, steps + 1):
            reply = client.get(f"/static/pics/bot/{guide}-{step}.jpg?v=1")
            assert reply.status_code == 200 and reply.headers["content-type"] == "image/jpeg", (guide, step)


def test_curtain_never_locks_the_site(new_client):
    """Заставка видна до стилей и шрифта, стоит на тех же местах, что и полка, и не мешает, если скрипты не доехали."""
    page = new_client().get("/").text
    head, body = page.split("</head>")
    outside = re.sub(r"<noscript>.*?</noscript>", "", head, flags=re.S)
    assert 'rel="stylesheet"' not in outside  # ни одна таблица стилей не держит первый кадр
    assert ".intro{display:none}" in head and "@keyframes gone" in head
    assert body.index('class="intro"') < body.index("boot.js") < body.index("site.css")
    shelf = re.search(r'<g id="v-shelf">(.*?)</g>', body, re.S)[1]
    goods = [(kind, int(x), int(y)) for kind, x, y in re.findall(r'href="#v-(\w+)" x="(-?\d+)" y="(\d+)"', shelf)]
    curtain = [(kind, int(x), int(top) + 130) for x, left, top, kind in
               re.findall(r'data-x="(-?\d+)" style="left:(-?\d+)px;top:(\d+)px"[^>]*><use href="#v-(\w+)"', body)]
    assert goods == curtain and len(goods) == 38 and ("milk", 0, 176) in goods


def test_plain_story_promises_what_the_site_sells(new_client):
    """«Подробнее»: те же цена и срок, что на странице, и понятно, что «Речная» это пекарня."""
    page = new_client().get("/").text
    story = re.search(r'<dialog class="tale".*?</dialog>', page, re.S)[0]
    price = re.search(r'<p class="sum">(.+?)</p>', page)[1]
    assert f"{price} за пекарню в месяц, первые две недели бесплатно" in story
    assert "data-tale" in page and "Кому подойдёт" in story and "Закрыть" in story
    assert "Речная прислала" not in page and "Пекарня «Речная» прислала фото" in page


def test_one_bakery_is_welcome_too(new_client):
    """Сервис годится и одной пекарне: текст не должен звать только сети."""
    client = new_client()
    page, signup = client.get("/").text, client.get("/signup").text
    assert "несколько пекарен" not in page and "Владельцу пекарни или сети" in page
    assert "Название пекарни или сети" in signup and "Как называется ваша сеть" not in signup


def test_top_never_slides_sideways(new_client):
    """Полка шире экрана: с overflow:hidden Tab или поиск по странице уводили весь верх вбок."""
    css = new_client().get("/static/site.css").text
    hero = re.search(r"\.hero\{([^}]*)\}", css)[1]
    assert hero.endswith("overflow:hidden;overflow:clip")
