"""Правила срока годности.

ИИ или человек сообщает, что напечатано на упаковке. Просрочено или нет, решает этот код.
«Годен до 21.12» значит, что 21.12 продавать ещё можно, а 22.12 уже нельзя.
"""
import calendar
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

EXPIRED, TODAY, SOON, OK, ASK = "expired", "today", "soon", "ok", "ask"
UNDATED = "undated"  # на упаковке нет срока, бывает одна дата фасовки
BAD = (EXPIRED, UNDATED)  # такое продавать нельзя
NO_DATE = "На упаковке нет срока"
SOON_DAYS = 2
OLDEST = timedelta(days=3 * 365)
FARTHEST = timedelta(days=6 * 365)


@dataclass(frozen=True)
class Label:
    """Прочитанное с упаковки. Даты строками: ГГГГ-ММ-ДД, срок «до» бывает ГГГГ-ММ."""
    use_by: str | None = None
    use_by_time: str | None = None
    made: str | None = None
    made_time: str | None = None
    life: int | None = None
    life_unit: str | None = None  # hours, days, months


@dataclass(frozen=True)
class Verdict:
    state: str
    until: datetime | None = None
    days: int | None = None
    why: str = ""

    @property
    def text(self) -> str:
        if self.state == ASK:
            return self.why
        if self.state == EXPIRED:
            return f"Просрочено на {self.days} {plural(self.days)}" if self.days else "Срок вышел сегодня"
        if self.state == TODAY:
            return "Годен до конца дня" if self.until.time() == END else f"Годен сегодня до {self.until:%H:%M}"
        left = "остался" if plural(self.days) == "день" else "осталось"
        return f"В сроке, {left} {self.days} {plural(self.days)}"


END = time(23, 59, 59)


def plural(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return "день"
    return "дня" if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else "дней"


def with_year(text: str | None, today: date) -> str | None:
    """На продуктах со сроком до 72 часов год могут не печатать. Для ММ-ДД берём год, при котором дата ближе к сегодня."""
    if not text or len(text) != 5:
        return text
    near = []
    for year in (today.year - 1, today.year, today.year + 1):
        try:
            near.append(date.fromisoformat(f"{year}-{text}"))
        except ValueError:
            continue
    return min(near, key=lambda day: abs(day - today)).isoformat() if near else text


def _clock(text: str) -> time:
    """Только ЧЧ:ММ. С часовым поясом или секундами пусть смотрит человек."""
    if len(text) != 5 or text[2] != ":":  # «10-00» Python понимает как часовой пояс
        raise ValueError(text)
    return time.fromisoformat(text)


def _add_months(day: date, months: int) -> date:
    index = day.year * 12 + day.month - 1 + months
    year, month = index // 12, index % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def _until(label: Label) -> tuple[datetime | None, str]:
    if label.use_by:
        if len(label.use_by) == 7:
            first = date.fromisoformat(label.use_by + "-01")
            day = first.replace(day=calendar.monthrange(first.year, first.month)[1])
        else:
            day = date.fromisoformat(label.use_by)
        return datetime.combine(day, _clock(label.use_by_time) if label.use_by_time else END), ""
    if not label.made:
        return None, "Дату не видно, введите её сами"
    if not label.life or label.life <= 0:
        return None, "Есть дата изготовления, но не виден срок хранения"
    made = date.fromisoformat(label.made)
    if label.life_unit == "hours":
        if not label.made_time:
            return None, "Срок в часах, а времени изготовления нет"
        return datetime.combine(made, _clock(label.made_time)) + timedelta(hours=label.life), ""
    if label.life_unit == "days":
        day = made + timedelta(days=label.life)
    elif label.life_unit == "months":
        day = _add_months(made, label.life)
    else:
        return None, "Непонятно, срок в часах, днях или месяцах"
    return datetime.combine(day, _clock(label.made_time) if label.made_time else END), ""


def judge(label: Label, now: datetime) -> Verdict:
    """now: местное время точки, без часового пояса."""
    try:
        if label.made and date.fromisoformat(label.made) > now.date():
            return Verdict(ASK, why="Дата изготовления ещё не наступила, проверьте")
        until, why = _until(label)
    except (ValueError, OverflowError):
        return Verdict(ASK, why="Такой даты не бывает, проверьте")
    if until is None:
        return Verdict(ASK, why=why)
    if not now - OLDEST <= until <= now + FARTHEST:
        return Verdict(ASK, until, why="Дата слишком далеко от сегодняшней, проверьте")
    return weigh(until, now)


def weigh(until: datetime, now: datetime) -> Verdict:
    """Срок известен, осталось сравнить с сегодняшним днём."""
    days = (until.date() - now.date()).days
    if until < now:
        return Verdict(EXPIRED, until, -days)
    if days == 0:
        return Verdict(TODAY, until, 0)
    return Verdict(SOON if days <= SOON_DAYS else OK, until, days)
