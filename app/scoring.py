"""Подсчёт балла проверки. Только целые числа, чтобы 23 из 40 всегда давало 58."""
from dataclasses import dataclass

YES, NO, NA = "yes", "no", "na"
ANSWERS = (YES, NO, NA)


@dataclass(frozen=True)
class Item:
    points: int
    answer: str | None = None
    critical: bool = False
    need_photo: bool = False
    has_photo: bool = False


@dataclass(frozen=True)
class Result:
    score: int | None  # None: все пункты «Не относится», оценивать нечего
    earned: int
    maximum: int
    critical_failed: bool


def calculate(items: list[Item]) -> Result:
    used = [i for i in items if i.answer in (YES, NO)]
    maximum = sum(i.points for i in used)
    earned = sum(i.points for i in used if i.answer == YES)
    score = (200 * earned + maximum) // (2 * maximum) if maximum else None
    critical = any(i.critical and i.answer == NO for i in used)
    return Result(score, earned, maximum, critical)


def problems(items: list[Item]) -> list[tuple[int, str]]:
    """Что мешает завершить проверку: номер пункта с нуля и причина."""
    found = []
    for n, item in enumerate(items):
        if item.answer not in ANSWERS:
            found.append((n, "нет ответа"))
        elif item.need_photo and not item.has_photo and item.answer != NA:
            found.append((n, "нет фото"))
    return found


def level(score: int | None, critical_failed: bool) -> str:
    if score is None:
        return "none"
    if critical_failed or score < 70:
        return "bad"
    return "mid" if score < 90 else "good"
