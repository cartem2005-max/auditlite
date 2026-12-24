"""Баллы и главный экран: веса, «не применимо», границы, порядок пекарен, динамика."""
import pytest

from helpers import audit, clock, quick_disk, quick_passwords  # noqa: F401
from stories import no_background, invariants, login, network, point, screen, tasks  # noqa: F401
from test_flow import one, write

# в готовом чек-листе: 1, 2 по 3 балла, 6 и 11 по 10, 3, 5, 10, 13 опасные по 25


@pytest.mark.parametrize("no, score, level", [
    ((), 100, "good"),
    ((6, 1), 87, "mid"),
    ((6, 11, 12), 70, "mid"),
    ((6, 11, 12, 1), 67, "bad"),
    ((3,), 75, "bad"),  # опасное красит, хотя балл выше 70
    ((3, 5, 10, 13, 20), 0, "bad"),  # ниже нуля не бывает
])
def test_score_and_colour_by_what_is_broken(new_client, no, score, level):
    owner = network(new_client, "Лесная")
    audit(owner, no=no)
    assert (point()["score"], point()["level"]) == (score, level)
    page = owner.get("/app/audits/1/result").text
    assert f'<div class="num">{score}</div>' in page or not no
    invariants()


def test_nothing_applies_anywhere(new_client):
    owner = network(new_client, "Лесная", "Мира")
    audit(owner, na=range(1, 21))
    one_ = point()
    assert (one_["score"], one_["level"], one_["critical"], one_["delta"]) == (None, "none", False, None)
    assert "Замечаний нет" in owner.get("/app/audits/1/result").text and "нет</span>" in owner.get("/app/points/1").text
    assert "Нет оценки" in owner.get("/r/" + one("SELECT report_token FROM audits")[0]).text
    assert "None" not in owner.get("/app").text and "Всё готово" not in owner.get("/app").text  # проверка была
    audit(owner, na=range(1, 21), point=2)
    assert "Срочных проблем нет" in owner.get("/app").text
    invariants()


def test_only_one_item_applies(new_client):
    owner = network(new_client, "Лесная")
    audit(owner, no=(1,), na=range(2, 21))
    assert point()["score"] == 97


def test_score_after_nothing_to_score_has_no_dynamics(clock, new_client):
    owner = network(new_client, "Лесная")
    audit(owner, na=range(1, 21))
    clock.set(2026, 12, 24, 9)
    audit(owner, no=(6,))
    assert (point()["score"], point()["delta"], point()["was"]) == (90, None, None)
    clock.set(2026, 12, 25, 9)
    audit(owner, na=range(1, 21))
    assert (point()["score"], point()["delta"], point()["level"]) == (None, None, "none")
    assert "None" not in owner.get("/app").text


def test_dynamics_goes_up_and_down(clock, new_client):
    owner = network(new_client, "Лесная")
    seen = []
    for day, no in ((1, (3,)), (2, ()), (3, (6, 11)), (4, (6, 11))):
        clock.set(2026, 12, day, 9)
        audit(owner, no=no)
        seen.append((point()["score"], point()["delta"]))
    assert seen == [(75, None), (100, 25), (80, -20), (80, 0)]
    assert "<small>+" not in owner.get("/app").text


def test_order_of_bakeries_on_the_main_screen(clock, new_client):
    """Сначала красные, худшие выше, потом жёлтые, потом непроверенные, потом зелёные."""
    owner = network(new_client, "Зелёная", "Жёлтая", "Новая", "Красная", "Чёрная", "Просрочка")
    audit(owner, point=1)
    audit(owner, point=2, no=(6, 11))
    audit(owner, point=4, no=(3,))
    audit(owner, point=5, no=(3, 5, 10))
    audit(owner, point=6, no=(1,), send=True)
    write("UPDATE tasks SET due_at='2026-12-23T11:00' WHERE point_id=6")
    assert [p["name"] for p in screen()] == ["Чёрная", "Красная", "Просрочка", "Жёлтая", "Новая", "Зелёная"]
    page = owner.get("/app").text
    listed = page.split('<ul class="rows">')[1].split("</ul>")[0]
    places = [listed.index(n) for n in ("Чёрная", "Красная", "Просрочка", "Жёлтая", "Новая", "Зелёная")]
    assert places == sorted(places) and "Требуют внимания: 3" in page


def test_main_screen_after_every_step(new_client, picture):
    owner = network(new_client, "Лесная")

    def home():
        return owner.get("/app").text

    assert "Всё готово, можно проверять" in home() and "Ещё не проверяли" in home()
    audit_id = audit(owner, no=(3, 6))
    assert "Замечания не отправлены" in home() and "В работе: 2" in home() and "Одна пекарня" in home()
    owner.post(f"/app/audits/{audit_id}/send")
    assert "Замечания не отправлены" not in home() and "В работе: 2" in home()
    shift = login(new_client, "lesnaya")
    first, second = [t["id"] for t in tasks()]
    shift.post(f"/my/tasks/{first}", files=picture)
    assert "Исправлено, подтвердите" in home() and "1 из 2" in home() and "Ждут подтверждения: 1" in home()
    assert '<span class="s">65' in home()  # пока не принято, балл прежний
    owner.post(f"/app/tasks/{first}/accept")
    assert "Исправлено, подтвердите" not in home() and "было 65" in home() and '<span class="s">90' in home()
    owner.post(f"/app/tasks/{first}/reopen", data={"comment": "нет, вернулось"})
    assert '<span class="s">65' in home() and "было" not in home() and "В работе: 2" in home()
    for task_id in (first, second):
        shift.post(f"/my/tasks/{task_id}", files=picture)
        owner.post(f"/app/tasks/{task_id}/accept")
    assert '<span class="s">100' in home() and "Срочных проблем нет" in home() and "Проверяли " in home()
    invariants()


def test_bakery_sees_would_be_score_and_checker_the_real_one(new_client, picture):
    owner = network(new_client, "Лесная")
    audit(owner, no=(6, 11), send=True)
    shift = login(new_client, "lesnaya")
    for t in tasks():
        shift.post(f"/my/tasks/{t['id']}", files=picture)
    assert "Будет</small>100" in shift.get("/my/audits/1").text
    assert point()["score"] == 80
    owner.post(f"/app/tasks/{tasks()[0]['id']}/accept")
    assert point()["score"] == 90
    report = owner.get("/r/" + one("SELECT report_token FROM audits")[0]).text
    assert "С принятыми исправлениями: 90" in report
    owner.post(f"/app/tasks/{tasks()[1]['id']}/accept")
    assert "Стало</small>100" in shift.get("/my/audits/1").text


def test_own_weights_count(new_client):
    """Свои пункты с разной ценой: 25, 10 и 3 балла снимаются как написано."""
    owner = network(new_client, "Лесная")
    for text, price in (("Свой опасный", 25), ("Свой средний", 10), ("Свой мелкий", 3)):
        owner.post("/app/checklist/items/new", data={"question": text, "section": "Зал", "points": price})
    owner.post("/app/checklist/save")
    own = [r[0] for r in __import__("test_flow").rows("SELECT pos FROM template_items WHERE question LIKE 'Свой%' ORDER BY points")]
    audit(owner, no=own)
    assert point()["score"] == 62 and point()["critical"]
    invariants()
