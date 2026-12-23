"""Готовый чек-лист пекарни и заполненная сеть для показа. Все названия, люди и баллы выдуманы."""
import hashlib
import logging
from datetime import datetime, timedelta, timezone

from . import config, service
from .db import connect, insert, utcnow

# Сколько баллов снимает одно нарушение. Опасное: можно отравить человека или получить штраф и остановку работы.
DANGER, SERIOUS, MINOR = 25, 10, 3
# раздел, вопрос, цена, фото, вид, задача, откуда требование
# «п.» это СанПиН 2.3/2.4.4282-26 (действует с 01.09.2026), «СП» это СП 2.3.6.4281-26 для торговли, «сеть» это обычный порядок сетей
_ITEMS = [
    ("Зал", "Вход, зал и столики чистые", MINOR, 0, "plain", "Убрать зал", "п. 21"),
    ("Зал", "Витрина чистая, у каждой позиции есть ценник", MINOR, 1, "plain", "Привести витрину в порядок", "сеть"),
    ("Зал", "Вчерашних салатов и горячего в продаже нет", DANGER, 0, "plain", "Снять вчерашнее с продажи", "п. 32"),
    ("Зал", "Торты, пирожные и салаты в сроке", DANGER, 1, "expiry", "Снять с продажи просроченное", "п. 32"),
    ("Зал", "Торты, пирожные и салаты стоят на холоде", DANGER, 0, "plain", "Убрать торты и салаты на холод", "п. 32"),
    ("Зал", "Покупателю могут показать состав и аллергены", SERIOUS, 0, "plain", "Подготовить состав и аллергены", "п. 43"),
    ("Холодильник", "Молоко, сливки и начинки в сроке", DANGER, 1, "expiry", "Списать просроченное", "п. 28"),
    ("Холодильник", "На термометрах от 2 до 6 градусов тепла", DANGER, 1, "plain", "Наладить температуру в холодильнике", "п. 28, 40"),
    ("Холодильник", "На всех контейнерах есть этикетка с датой", SERIOUS, 1, "plain", "Подписать контейнеры", "сеть"),
    ("Холодильник", "Сырое лежит отдельно от готового", DANGER, 0, "plain", "Разложить сырое отдельно от готового", "п. 29"),
    ("Цех", "Столы, печь и пол чистые", SERIOUS, 0, "plain", "Убрать цех", "п. 21"),
    ("Цех", "Доски и ножи для сырого и готового разные и подписаны", SERIOUS, 0, "plain", "Разделить и подписать доски и ножи", "п. 29"),
    ("Цех", "Насекомых, мышей и их следов нет", DANGER, 0, "plain", "Вызвать обработку от вредителей", "п. 26"),
    ("Цех", "Моющие средства подписаны и стоят отдельно от еды", SERIOUS, 0, "plain", "Убрать моющие средства от еды", "п. 46, 47"),
    ("Цех", "Мука, сахар и хлеб стоят не на полу", MINOR, 0, "plain", "Убрать мешки с пола", "СП, п. 44"),
    ("Цех", "Мусорные вёдра с крышкой и не переполнены", MINOR, 0, "plain", "Вынести мусор и закрыть вёдра", "СП, п. 73"),
    ("Сотрудники", "Форма чистая, волосы убраны", SERIOUS, 0, "plain", "Проверить форму сотрудников", "п. 31"),
    ("Сотрудники", "У раковины есть мыло и полотенца", SERIOUS, 0, "plain", "Поставить мыло и полотенца", "п. 31"),
    ("Сотрудники", "Медкнижки на месте, журналы за сегодня заполнены", SERIOUS, 0, "plain", "Заполнить журналы, собрать медкнижки", "п. 24, 25, 35"),
    ("Сотрудники", "На смене все здоровы", DANGER, 0, "plain", "Отпустить заболевшего со смены", "п. 25"),
]
CHECKLIST_NAME = "Пекарня, обычная проверка"
CHECKLIST = [{"section": section, "question": question, "points": points, "need_photo": photo, "critical": points == DANGER,
              "kind": kind, "task_title": task} for section, question, points, photo, kind, task, _ in _ITEMS]
_FIRST_VERSION = "2719b5b6ef10"  # отпечаток прежнего набора из 11 вопросов

# точка, сколько дней назад проверяли, пункты с ответом «Нет» в каждой проверке
_POINTS = [
    ("Лесная, 4", (16, 2), (3, 9), (2, 7, 11)),
    ("Мира, 18", (9, 2), (2, 9, 17), (6, 11)),
    ("Вокзальная", (9, 2), (9, 12), (18,)),
    ("Садовая, 5", (9, 2), (9,), (16,)),
    ("Южный рынок", (9, 2), (15,), ()),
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


def fingerprint(questions: list[str]) -> str:
    return hashlib.sha256("|".join(questions).encode()).hexdigest()[:12]


def refresh_checklists() -> None:
    """Сети, которые взяли прежний готовый чек-лист и не меняли его, получают новый. Старые проверки остаются как были."""
    con = connect()
    try:
        for template in con.execute("SELECT id FROM templates WHERE name=?", (CHECKLIST_NAME,)).fetchall():
            questions = [r["question"] for r in con.execute("SELECT question FROM template_items WHERE template_id=? ORDER BY pos", (template["id"],))]
            if fingerprint(questions) == _FIRST_VERSION:
                service.save_items(con, template["id"], CHECKLIST)
        con.commit()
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
