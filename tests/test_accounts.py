"""Регистрация, вход, ограничения на перебор и потолки."""
import pytest

from app import config, guard, service
from test_flow import enter, one, rows, write
from helpers import owner_of, quick_disk, quick_passwords, shift_of  # noqa: F401

FORM = {"company": "Хлеб", "name": "Анна", "email": "a@example.com", "password": "anna-hleb-2"}


@pytest.mark.parametrize("field, value, words", [
    ("company", "   ", "название пекарни или сети"), ("name", "  ", "Напишите имя"), ("email", "anna", "Проверьте почту"),
    ("email", "anna@mail", "Проверьте почту"), ("email", "an na@mail.ru", "Проверьте почту"),
    ("email", "a@" + "b" * 260 + ".ru", "Проверьте почту"), ("password", "h1-b2-c", "от 8 знаков"),
    ("password", "hleb-sol-7" * 21, "до 200 знаков"), ("password", "moy-parol-77", "легко подобрать"),
])
def test_bad_signup_leaves_nothing(new_client, field, value, words):
    page = new_client().post("/signup", data={**FORM, field: value})
    assert page.status_code == 400 and words in page.text
    assert one("SELECT COUNT(*) FROM companies")[0] == 0 and one("SELECT COUNT(*) FROM users")[0] == 0


@pytest.mark.parametrize("typed", ["A@Example.com", "  a@example.com ", "A@EXAMPLE.COM"])
def test_email_case_and_spaces_do_not_matter(new_client, typed):
    owner = owner_of(new_client)
    assert enter(owner, typed, "anna-hleb-2").url.path == "/app"


@pytest.mark.parametrize("typed", ["lesnaya", "LESNAYA", " Lesnaya ", "Лесная", "лесная "])
def test_shift_may_type_login_any_way(new_client, typed):
    owner_of(new_client)
    assert shift_of(new_client, typed)


@pytest.mark.parametrize("name, login", [("Щёлково", "schelkovo"), ("Coffee Bar №1", "coffee-bar-1"),
                                         ("  Ленина,   5/2  ", "lenina-5-2"), ("Ъ" * 80, "pekarnya")])
def test_login_is_made_from_any_name(new_client, name, login):
    owner = owner_of(new_client)
    owner.post("/app/points", data={"name": name, "password": "smena-hleb-3"})
    assert rows("SELECT login FROM point_list")[-1]["login"] == login


def test_same_street_in_two_networks_asks_for_the_login(new_client):
    """«Лесная» есть у обеих сетей. Вторую по названию не пустим к первой, а подскажем набрать логин."""
    owner_of(new_client)
    owner = owner_of(new_client, "b@example.com")
    owner.post("/app/points/2/password", data={"password": "svoya-hleb-8"})
    assert new_client().post("/login", data={"email": "Лесная", "password": "smena-hleb-3"}).url.path == "/my"
    refused = new_client().post("/login", data={"email": "Лесная", "password": "svoya-hleb-8"})
    assert refused.status_code == 400 and "латинскими буквами" in refused.text
    login = one("SELECT u.email FROM users u JOIN points p ON p.user_id=u.id WHERE p.id=2")[0]
    assert new_client().post("/login", data={"email": login, "password": "svoya-hleb-8"}).url.path == "/my"


def test_password_equal_to_russian_name_is_refused(new_client):
    owner = owner_of(new_client)
    owner.post("/app/points", data={"name": "Вокзальная", "password": "Вокзальная1"})
    assert one("SELECT COUNT(*) FROM points")[0] == 1


def test_password_change_refuses_login_like_and_keeps_old(new_client):
    owner = owner_of(new_client)
    assert "логин" in owner.post("/app/points/1/password", data={"password": "Lesnaya2026"}).text
    assert shift_of(new_client)


@pytest.fixture
def later(monkeypatch):
    """Ручные часы для счётчиков попыток."""
    now = [1000.0]
    monkeypatch.setattr(guard.time, "monotonic", lambda: now[0])
    return lambda seconds: now.__setitem__(0, now[0] + seconds)


@pytest.mark.parametrize("wait, code", [(899, 429), (900, 200)])
def test_blocked_login_opens_in_fifteen_minutes(new_client, later, wait, code):
    owner_of(new_client)
    shift = new_client()
    codes = [shift.post("/login", data={"email": "lesnaya", "password": "mimo-kassy-1"}).status_code for _ in range(9)]
    assert codes == [400] * 8 + [429]
    later(wait)
    assert shift.post("/login", data={"email": "lesnaya", "password": "smena-hleb-3"}).status_code == code


def test_one_login_cannot_be_guessed_from_many_addresses(later):
    for limit in guard.ALL:
        limit.seen.clear()
    assert [guard.login_allowed("lesnaya", f"10.0.{n // 250}.{n}") for n in range(301)] == [True] * 300 + [False]
    assert guard.login_allowed("mira", "10.0.0.99")


@pytest.mark.parametrize("first, second, same", [
    ("2001:db8:1:2::1", "2001:db8:1:2:ffff::9", True), ("2001:db8:1:2::1", "2001:db8:1:3::1", False),
    ("203.0.113.7", "203.0.113.8", False),
])
def test_ipv6_neighbours_count_as_one_visitor(monkeypatch, first, second, same):
    from starlette.requests import Request
    monkeypatch.setattr(config, "PROXY_HOPS", 0)
    seen = [guard.visitor(Request({"type": "http", "headers": [], "client": (ip, 1)})) for ip in (first, second)]
    assert (seen[0] == seen[1]) is same


def test_signup_ceiling_leaves_no_half_network(new_client, later):
    client = new_client()
    for n in range(11):
        page = client.post("/signup", data={**FORM, "email": f"u{n}@example.com"})
    assert page.status_code == 429 and one("SELECT COUNT(*) FROM companies")[0] == 10
    later(3600)
    assert client.post("/signup", data={**FORM, "email": "late@example.com"}).status_code == 200


def test_exactly_the_allowed_number_of_bakeries(new_client, monkeypatch):
    monkeypatch.setattr(config, "POINTS_LIMIT", 2)
    owner = owner_of(new_client)
    assert owner.post("/app/points", data={"name": "Мира", "password": "smena-hleb-3"}).url.path == "/app/points/2"
    assert "до 2 пекарен" in owner.post("/app/points", data={"name": "Садовая", "password": "smena-hleb-3"}).text


def test_password_of_8_and_200_is_fine():
    for password in ("h1-b2-c3", "hleb-sol-7" * 20):
        assert service.new_password(password) == password


def test_checker_changes_own_password(new_client):
    """Старый вход на другом телефоне закрывается, этот остаётся, прежний пароль больше не подходит."""
    owner, phone = owner_of(new_client), new_client()
    old, new = "anna-hleb-2", "bulka-svezhaya-7"
    assert phone.post("/login", data={"email": "a@example.com", "password": old}).url.path == "/app"
    assert "/app/me" in owner.get("/app").text and "a@example.com" in owner.get("/app/me").text
    page = owner.post("/app/me/password", data={"current": old, "password": new})
    assert page.url.path == "/app/me" and "Пароль сменили" in page.text and owner.get("/app").url.path == "/app"
    assert phone.get("/app").url.path == "/login"
    assert phone.post("/login", data={"email": "a@example.com", "password": old}).status_code == 400
    assert phone.post("/login", data={"email": "a@example.com", "password": new}).url.path == "/app"


@pytest.mark.parametrize("current, password, words", [
    ("ne-tot-parol-1", "bulka-svezhaya-7", "Текущий пароль не подходит"), ("anna-hleb-2", "123", "от 8 знаков"),
    ("anna-hleb-2", "anna-hleb-2", "тот же пароль"), ("anna-hleb-2", "a@example.com", "повторяет почту"),
])
def test_bad_password_change_keeps_everything(new_client, current, password, words):
    owner = owner_of(new_client)
    before = one("SELECT password_hash FROM users WHERE email='a@example.com'")[0]
    page = owner.post("/app/me/password", data={"current": current, "password": password})
    assert words in page.text and owner.get("/app").url.path == "/app"
    assert one("SELECT password_hash FROM users WHERE email='a@example.com'")[0] == before


def test_password_change_cannot_be_used_for_guessing(new_client):
    owner = owner_of(new_client)
    pages = [owner.post("/app/me/password", data={"current": f"mimo-kassy-{n}", "password": "bulka-svezhaya-7"}).text for n in range(9)]
    assert "не подходит" in pages[7] and "не подходит" not in pages[8]


def test_weak_new_password_does_not_lock_the_owner_out(new_client):
    """Старый пароль верный, значит, это свой человек: сколько бы раз ни отказали новому, вход не закрывается."""
    owner = owner_of(new_client)
    for _ in range(12):
        assert "от 8 знаков" in owner.post("/app/me/password", data={"current": "anna-hleb-2", "password": "123"}).text


def test_bakery_and_shared_network_cannot_change_checker_password(new_client):
    owner = owner_of(new_client)
    data = {"current": "anna-hleb-2", "password": "bulka-svezhaya-7"}
    assert new_client().post("/app/me/password", data=data).url.path == "/login"
    write("UPDATE companies SET is_demo=1")
    assert "Текущий пароль" not in owner.get("/app/me").text
    assert "поменять его нельзя" in owner.post("/app/me/password", data=data).text
