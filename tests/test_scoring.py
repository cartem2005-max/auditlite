import pytest

from app.scoring import NA, NO, YES, Item, calculate, level, problems


def test_all_yes_and_all_no():
    assert calculate([Item(5, YES), Item(10, YES)]).score == 100
    assert calculate([Item(5, NO), Item(10, NO)]).score == 0


def test_not_applicable_leaves_the_maximum():
    result = calculate([Item(80, YES), Item(15, NO, critical=True), Item(5, NA)])
    assert (result.score, result.maximum, result.critical_failed) == (84, 95, True)


def test_nothing_to_score():
    assert calculate([Item(5, NA), Item(5, NA, critical=True)]).score is None


@pytest.mark.parametrize("earned, maximum, score", [(1, 8, 13), (23, 40, 58), (1, 3, 33), (2, 3, 67)])
def test_half_goes_up(earned, maximum, score):
    assert calculate([Item(earned, YES), Item(maximum - earned, NO)]).score == score


def test_cannot_finish_without_answer_or_photo():
    items = [Item(5), Item(5, YES, need_photo=True), Item(5, NA, need_photo=True), Item(5, NO)]
    assert problems(items) == [(0, "нет ответа"), (1, "нет фото")]


def test_critical_is_bad_at_any_score():
    assert level(97, True) == "bad"
    assert [level(s, False) for s in (69, 70, 89, 90, None)] == ["bad", "mid", "mid", "good", "none"]
