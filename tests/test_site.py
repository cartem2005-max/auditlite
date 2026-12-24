"""Лендинг: ведёт куда надо и не обещает того, чего нет в сервисе."""
import re
from datetime import datetime

from app import catalog, config, market, service

from .test_flow import register
from .test_market import GOOD, site  # noqa: F401


def test_site_leads_only_to_request(site):  # noqa: F811
    page = site.get("/").text
    assert "/enter" not in page and "/login" not in page and "/signup" not in page  # с рекламы в сервис не ведём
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
