"""Статусы задачи: open -> review -> closed. Просрочка не хранится, а считается, иначе она врёт.

Пекарня присылает фото «после», задача ждёт проверяющего. Он принимает её или возвращает.
"""
from datetime import datetime, time, timedelta

OPEN, REVIEW, CLOSED = "open", "review", "closed"


class TaskError(ValueError):
    """Так с задачей нельзя, текст показываем человеку."""


def due(now: datetime, *, expired_product: bool, critical: bool) -> datetime:
    """Просрочку убрать сегодня, другое критичное завтра, остальное за три дня."""
    if expired_product:
        evening = datetime.combine(now.date(), time(20))
        return evening if now < evening - timedelta(hours=1) else now + timedelta(hours=1)
    return datetime.combine(now.date() + timedelta(days=1 if critical else 3), time(20))


def again(now: datetime, before: datetime, *, expired_product: bool) -> datetime:
    """Вернули на переделку: даём время до завтра. Если проверяющий ставил срок дальше, он остаётся."""
    return max(before, due(now, expired_product=expired_product, critical=True))


def submit(status: str, new_photos: int) -> str:
    if status != OPEN:
        raise TaskError("Фото уже отправлено")
    if new_photos < 1:
        raise TaskError("Нужно фото «после»")
    return REVIEW


def accept(status: str) -> str:
    if status == CLOSED:
        raise TaskError("Уже принято")
    if status != REVIEW:
        raise TaskError("Принимать пока нечего: фото «после» нет")
    return CLOSED


def reopen(status: str, comment: str) -> str:
    if status == OPEN:
        raise TaskError("Задача и так в пекарне")
    if not comment.strip():
        raise TaskError("Напишите, что переделать")
    return OPEN


def overdue(status: str, due_at: datetime, now: datetime) -> bool:
    return status == OPEN and now > due_at
