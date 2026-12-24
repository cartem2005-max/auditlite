from app.scoring import NA, NO, YES, Item, calculate, level, problems


def test_all_yes_and_all_no():
    assert calculate([Item(5, YES), Item(10, YES)]).score == 100
    assert calculate([Item(60, NO), Item(50, NO)]).score == 0  # ниже нуля не бывает


def test_each_violation_costs_its_own_price():
    result = calculate([Item(25, NO, critical=True), Item(10, NO), Item(3, YES), Item(25, NA)])
    assert (result.score, result.lost, result.critical_failed) == (65, 35, True)


def test_price_does_not_depend_on_checklist_length():
    short, long = [Item(25, NO)], [Item(25, NO)] + [Item(10, YES)] * 30
    assert calculate(short).score == calculate(long).score == 75


def test_nothing_to_score():
    assert calculate([Item(5, NA), Item(5, NA, critical=True)]).score is None


def test_cannot_finish_without_answer_or_photo():
    items = [Item(5), Item(5, YES, need_photo=True), Item(5, NA, need_photo=True), Item(5, NO)]
    assert problems(items) == [(0, "не отмечено"), (1, "нет фото")]


def test_critical_is_bad_at_any_score():
    assert level(97, True) == "bad"
    assert [level(s, False) for s in (69, 70, 89, 90, None)] == ["bad", "mid", "mid", "good", "none"]
