"""Готовый чек-лист пекарни и заполненная сеть для показа. Все названия, люди и баллы выдуманы."""
import logging
from datetime import datetime, timedelta, timezone

from . import config, service
from .db import connect, insert, utcnow

# раздел, вопрос, баллы, фото, критичный, вид, задача
_ITEMS = [
    ("Зал", "Вход и зал чистые, столы протёрты", 5, 0, 0, "plain", "Убрать зал"),
    ("Зал", "Витрина чистая, у каждой позиции есть ценник", 10, 1, 0, "plain", "Привести витрину в порядок"),
    ("Зал", "Вчерашней выпечки на витрине нет", 10, 0, 1, "plain", "Снять вчерашнюю выпечку"),
    ("Холодильник", "Молоко, сливки и начинки в сроке", 20, 1, 1, "expiry", "Списать просроченное"),
    ("Холодильник", "Торты и салаты на продажу в сроке", 15, 1, 1, "expiry", "Снять с продажи просроченное"),
    ("Холодильник", "На всех контейнерах есть этикетка с датой", 10, 1, 0, "plain", "Подписать контейнеры"),
    ("Холодильник", "Сырое лежит отдельно от готового", 10, 0, 1, "plain", "Разложить сырое отдельно от готового"),
    ("Цех", "Столы, печь и пол чистые", 5, 0, 0, "plain", "Убрать цех"),
    ("Цех", "Сотрудники в чистой форме, волосы убраны", 5, 0, 0, "plain", "Проверить форму сотрудников"),
    ("Цех", "У раковины есть мыло и полотенца", 5, 0, 0, "plain", "Поставить мыло и полотенца"),
    ("Цех", "Мука и сахар стоят не на полу", 5, 0, 0, "plain", "Убрать мешки с пола"),
]
CHECKLIST_NAME = "Пекарня, обычная проверка"
CHECKLIST = [dict(zip(("section", "question", "points", "need_photo", "critical", "kind", "task_title"), row)) for row in _ITEMS]

# точка, сколько дней назад проверяли, пункты с ответом «Нет» в каждой проверке
_POINTS = [
    ("Лесная, 4", (16, 9), (3, 6), (2, 4, 8)),
    ("Мира, 18", (9, 2), (2, 6, 8), (2, 7)),
    ("Вокзальная", (9, 2), (2,), (6,)),
    ("Садовая, 5", (9, 2), (6,), (9,)),
    ("Южный рынок", (9, 2), (8,), ()),
]
READY_CHECKER, READY_STAFF = "anna@pekarni.test", "lesnaya-4"


def ready_network() -> None:
    """Заполненная сеть: проверяющий и вход у каждой пекарни. Создаётся один раз при запуске, если в настройках есть READY_PASSWORD."""
    if not config.READY_PASSWORD:
        return
    con = connect()
    try:
        if not con.execute("SELECT 1 FROM users WHERE email=?", (READY_CHECKER,)).fetchone():
            _fill(con, config.READY_PASSWORD)
            con.commit()
    except service.ServiceError as error:  # из-за плохого пароля в настройках сервис не должен падать по кругу
        logging.getLogger("uvicorn.error").warning("Заполненная сеть не создана: %s", error)
    finally:
        con.close()


def _fill(con, password: str) -> None:
    company = insert(con, "companies", name="Наши пекарни", is_demo=1, created_at=utcnow())
    service.add_checker(con, company, "Анна", READY_CHECKER, password)
    template = service.create_template(con, company, CHECKLIST_NAME, CHECKLIST)
    for name, ages, *history in _POINTS:
        point = service.add_point(con, company, name, password)
        for days, failed in zip(ages, history):
            _past_audit(con, company, point, template, days, failed)


def _past_audit(con, company: int, point: int, template: int, days: int, failed: tuple[int, ...]) -> None:
    """Прошлая проверка считается теми же правилами, что и настоящая, только без фото."""
    audit_id = service.start_audit(con, company, point, template)
    for item in service.items(con, audit_id):
        bad = item["pos"] in failed
        con.execute("UPDATE audit_items SET answer=? WHERE id=?", ("no" if bad else "yes", item["id"]))
        if bad and item["kind"] == "expiry":
            insert(con, "expiry_reads", audit_item_id=item["id"], product="Сливки 33 %", source="person",
                   use_by=(datetime.now() - timedelta(days=days + 1)).strftime("%Y-%m-%dT23:59"), state="expired",
                   verdict="Просрочено на 1 день", created_at=utcnow())
    audit = con.execute("SELECT a.*, p.tz FROM audits a JOIN points p ON p.id=a.point_id WHERE a.id=?",
                        (audit_id,)).fetchone()
    service.complete(con, audit, service.local_now(audit["tz"]).replace(hour=12) - timedelta(days=days))
    when = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    con.execute("UPDATE audits SET started_at=?, finished_at=?, sent_at=? WHERE id=?", (when, when, when, audit_id))
    if days > 5:
        con.execute("UPDATE tasks SET status='closed', closed_at=? WHERE audit_item_id IN "
                    "(SELECT id FROM audit_items WHERE audit_id=?)", (when, audit_id))
