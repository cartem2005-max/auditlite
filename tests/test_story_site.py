"""Сайт целиком: каждая ссылка каждой страницы, заголовки, тексты, оба положения BASE_PATH и заявка от начала до конца."""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from app import config, main, market
from helpers import quick_disk, quick_passwords  # noqa: F401
from stories import Page, no_background, network  # noqa: F401
from stories_world import look_around
from test_flow import rows, write

ROOT = Path(__file__).resolve().parents[1]


WALK = []  # обход долгий, а смотрят на него три теста


@pytest.fixture
def around(new_client, monkeypatch):
    if not WALK:
        monkeypatch.setattr(config, "LEADS_OWNER", "Пекарев П. П., @pekarev")
        monkeypatch.setattr(config, "TG_BOT_NAME", "bez_kroshek_bot")
        monkeypatch.setattr(config, "TG_BOT_TOKEN", "")
        WALK.append(look_around(main.web, new_client(), new_client(), new_client()))
    return WALK[0]


def test_every_link_and_button_of_every_page_works(around):
    pages, broken = around
    assert not broken, "\n".join(map(str, broken))
    seen = {link.split("?")[0] for _, link in pages}
    for part in ("/app/points/1", "/app/tasks/1", "/app/checklist/items/", "/my/tasks/2", "/app/me"):
        assert any(link.startswith(part) for link in seen), f"обход не дошёл до {part}"
    assert len(pages) > 50


def test_every_page_has_title_language_and_viewport(around):
    pages, _ = around
    bad = [(who, link) for (who, link), page in pages.items()
           if page.lang != "ru" or "width=device-width" not in page.viewport or len(page.title.strip()) < 3]
    assert not bad


def test_no_placeholders_and_no_program_words_on_screen(around):
    pages, _ = around
    bad = []
    for (who, link), page in pages.items():
        text = " ".join(page.words + [page.title])
        for found in re.finditer(r"\b(undefined|NaN|None|null|True|False|TODO|FIXME)\b|\{\{|\{%", text):
            bad.append((who, link, found[0]))
        if re.search(r"(?i)\b(demo|демо|lorem|ipsum)\b", text):
            bad.append((who, link, "демо или рыба"))
    assert not bad, bad[:10]


def test_the_same_walk_under_base_path(tmp_path):
    code = """
from fastapi.testclient import TestClient
from app import security
from app.main import app, web
slow = security.hashlib.scrypt
security.hashlib.scrypt = lambda data, **kw: slow(data, **{**kw, "n": 16})
from stories_world import look_around
def make():
    client = TestClient(app, base_url="https://example.com")
    client.__enter__()
    return client
pages, broken = look_around(web, make(), make(), make(), "/audit")
assert not broken, broken[:10]
assert len(pages) > 50, len(pages)
"""
    env = {**os.environ, "BASE_PATH": "/audit", "COOKIE_SECURE": "1", "DATA_DIR": str(tmp_path), "LEADS_OWNER": "Пекарев П. П., @pekarev",
           "TG_BOT_NAME": "bez_kroshek_bot", "TG_BOT_TOKEN": "", "ANTHROPIC_API_KEY": "", "READY_PASSWORD": "", "PYTHONUTF8": "1",
           "PYTHONPATH": os.pathsep.join([str(ROOT), str(ROOT / "tests")])}
    done = subprocess.run([sys.executable, "-W", "ignore", "-c", code], env=env, capture_output=True, text=True, encoding="utf-8", timeout=90)
    assert done.returncode == 0, done.stderr[-3000:]


@pytest.fixture
def visitor(new_client, monkeypatch):
    monkeypatch.setattr(config, "LEADS_OWNER", "Пекарев П. П., @pekarev")
    monkeypatch.setattr(config, "TG_BOT_TOKEN", "")
    return new_client()


def lead(**change):
    return {"name": "Олег", "contact": "@oleg_hleb", "size": "3–10", "agree": "1", **change}


def test_lead_from_the_landing_to_the_numbers(visitor, monkeypatch):
    monkeypatch.setattr(config, "NUMBERS_PASSWORD", "cifry-hleb-8")
    assert 'action="/request"' in visitor.get("/?from=vk").text
    for step in ("open", "try", "form"):
        assert visitor.post("/step", data={"name": step, "source": "vk"}).status_code == 204
    page = visitor.post("/request", data=lead(source="vk"))
    assert page.url.path == "/request/done"
    numbers = visitor.get("/numbers", auth=("x", "cifry-hleb-8")).text
    assert "Олег" in numbers and "@oleg_hleb" in numbers and "заявок: 1" in numbers


def test_person_fixes_the_contact_and_sends_again(visitor):
    for contact in ("oleg", "+7 999", "@ab", "oleg@hleb", "мой телефон 89991234567"):
        page = visitor.post("/request", data=lead(contact=contact))
        assert page.status_code == 400 and "Проверьте контакт" in page.text and f'value="{contact}"' in page.text, contact
        assert 'value="Олег"' in page.text and re.search(r'value="3–10" required checked', page.text)
    assert not rows("SELECT * FROM leads")
    assert visitor.post("/request", data=lead(contact="8 (999) 123-45-67")).url.path == "/request/done"
    assert [r["contact"] for r in rows("SELECT contact FROM leads")] == ["8 (999) 123-45-67"]


@pytest.mark.parametrize("change, words", [({"name": "   "}, "как к вам обращаться"), ({"size": ""}, "сколько у вас пекарен"),
                                           ({"size": "1000"}, "сколько у вас пекарен"), ({"agree": ""}, "Без согласия"),
                                           ({"contact": ""}, "Проверьте контакт")])
def test_half_filled_request_says_what_is_missing(visitor, change, words):
    page = visitor.post("/request", data={k: v for k, v in lead(**change).items() if v != ""})
    assert page.status_code == 400 and words in page.text and not rows("SELECT * FROM leads")


def test_same_person_three_times_then_next_day(visitor):
    for contact in ("@oleg_hleb", "t.me/oleg_hleb", "https://t.me/oleg_hleb/"):
        visitor.post("/request", data=lead(contact=contact, size="1–2"))
    assert len(rows("SELECT * FROM leads")) == 1
    write("UPDATE leads SET created_at=?", market.ago(2))
    visitor.post("/request", data=lead())
    assert len(rows("SELECT * FROM leads")) == 2


def test_eleventh_request_waits(visitor):
    codes = [visitor.post("/request", data=lead(contact=f"@nick_{n:02}")).status_code for n in range(11)]
    assert codes == [200] * 10 + [429] and len(rows("SELECT * FROM leads")) == 10


def test_long_and_strange_name_does_not_break_the_page(visitor):
    page = visitor.post("/request", data=lead(name="Олег " * 100 + "\U0001F950", contact="нет"))
    assert page.status_code == 400 and len(re.search(r'name="name"[^>]*value="([^"]*)"', page.text)[1]) <= 80
    assert visitor.post("/request", data=lead(name="Олег\nИванович  <b>")).url.path == "/request/done"
    assert rows("SELECT name FROM leads")[0]["name"] == "Олег Иванович <b>"


@pytest.mark.parametrize("who, path", [("checker", "/app/points/99"), ("staff", "/my/tasks/99")])
def test_from_an_error_page_there_is_a_way_back_to_work(new_client, monkeypatch, who, path):
    """Вошедший открыл старую ссылку. Кнопка с этой страницы должна вести туда, откуда можно вернуться в работу."""
    monkeypatch.setattr(config, "LEADS_OWNER", "Пекарев П. П., @pekarev")
    client = network(new_client, "Лесная")
    if who == "staff":
        client.post("/logout")
        client.post("/login", data={"email": "lesnaya", "password": "smena-hleb-3"})
    error = client.get(path)
    assert error.status_code == 404
    service = ("/app", "/my", "/enter", "/login")
    offered = [link for link in Page(error.text).links if not link.startswith(("/static", "http"))]
    onward = offered + [link for first in offered for link in Page(client.get(first).text).links]
    assert any(link.split("?")[0] in service for link in onward), f"с ошибки ведёт только {offered}, а там ни одной дороги в сервис"


@pytest.mark.parametrize("path", ["/app/tasks/1", "/my/audits/1"])
def test_guest_with_a_saved_link_is_led_to_the_entrance(new_client, path):
    page = new_client().get(path)
    assert page.status_code == 200 and page.url.path == "/login" and "password" in page.text
