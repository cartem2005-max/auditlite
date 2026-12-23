"""Копия базы раз в сутки в соседнюю папку, храним неделю. Вторую копию забирает сервер: своя не спасёт, если умрёт диск."""
import logging
import re
import threading

from . import config
from .db import connect, utcnow

KEEP = 7
log = logging.getLogger("uvicorn.error")


def make() -> None:
    folder = config.DATA_DIR / "backup"
    folder.mkdir(exist_ok=True)
    today = folder / f"app-{utcnow()[:10]}.db"
    if today.exists():
        return
    draft = today.with_suffix(".part")
    draft.unlink(missing_ok=True)
    con = connect()
    try:
        con.execute("VACUUM INTO ?", (str(draft),))  # целая копия, даже если в этот момент кто-то пишет
    finally:
        con.close()
    draft.replace(today)
    copies = sorted(p for p in folder.iterdir() if re.fullmatch(r"app-\d{4}-\d\d-\d\d\.db", p.name))
    for old in copies[:-KEEP]:
        old.unlink()


def every_day(stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            make()
        except Exception as error:  # noqa: BLE001 копия не вышла, а сервис должен работать
            log.warning("Копия базы не сделана: %s", error)
        stop.wait(3600)
