"""Статусы задачи. Хранятся два: open и closed. Просрочка считается на лету, иначе она врёт."""
from datetime import datetime, time, timedelta

OPEN, CLOSED = "open", "closed"


class TaskError(ValueError):
    """Так с задачей нельзя, текст показываем человеку."""


def due(now: datetime, *, expired_product: bool, critical: bool) -> datetime:
    """Просрочку убрать сегодня, другое критичное завтра, остальное за три дня."""
    if expired_product:
        evening = datetime.combine(now.date(), time(20))
        return evening if now < evening - timedelta(hours=1) else now + timedelta(hours=1)
    return datetime.combine(now.date() + timedelta(days=1 if critical else 3), time(20))


def close(status: str, new_photos: int) -> str:
    if status == CLOSED:
        raise TaskError("Задача уже закрыта")
    if new_photos < 1:
        raise TaskError("Нужно фото «после»")
    return CLOSED


def reopen(status: str, comment: str) -> str:
    if status == OPEN:
        raise TaskError("Задача и так открыта")
    if not comment.strip():
        raise TaskError("Напишите, что переделать")
    return OPEN


def overdue(status: str, due_at: datetime, now: datetime) -> bool:
    return status == OPEN and now > due_at
