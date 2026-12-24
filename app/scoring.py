"""Подсчёт балла проверки: сто минус цена каждого нарушения.

Не доля верных ответов: тогда в длинном чек-листе просроченное молоко стоило бы три балла, а в коротком тридцать.
"""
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
    undated: bool = False  # продукт сняли, а дату не ввели


@dataclass(frozen=True)
class Result:
    score: int | None  # None: все пункты «Не относится», оценивать нечего
    lost: int
    critical_failed: bool


def calculate(items: list[Item]) -> Result:
    used = [i for i in items if i.answer in (YES, NO)]
    lost = sum(i.points for i in used if i.answer == NO)
    score = max(0, 100 - lost) if used else None
    critical = any(i.critical and i.answer == NO for i in used)
    return Result(score, lost, critical)


def problems(items: list[Item]) -> list[tuple[int, str]]:
    """Что мешает завершить проверку: номер пункта с нуля и причина."""
    found = []
    for n, item in enumerate(items):
        if item.answer not in ANSWERS:
            found.append((n, "не отмечено"))
        elif item.need_photo and not item.has_photo and item.answer != NA:
            found.append((n, "нет фото"))
        elif item.undated and item.answer != NA:
            found.append((n, "не введена дата с последнего фото"))
    return found


def level(score: int | None, critical_failed: bool) -> str:
    if score is None:
        return "none"
    if critical_failed or score < 70:
        return "bad"
    return "mid" if score < 90 else "good"
