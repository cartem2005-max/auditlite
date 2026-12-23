"""Готовый чек-лист пекарни и демо-сеть. Все названия, люди и баллы выдуманы."""
from datetime import datetime, timedelta, timezone

from . import config, service
from .db import insert, utcnow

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
CHECKLIST = [dict(zip(("section", "question", "points", "need_photo", "critical", "kind", "task_title"), row)) for row in _ITEMS]

# точка, сотрудник, сколько дней назад проверяли, пункты с ответом «Нет» в каждой проверке
_POINTS = [
    ("Пекарня на Лесной", "Марина", (16, 9), (3, 6), (2, 4, 8)),
    ("Мира, 18", "Олег", (9, 2), (2, 6, 8), (2, 7)),
    ("Вокзальная", "Света", (9, 2), (2,), (6,)),
    ("Садовая, 5", "Рустам", (9, 2), (6,), (9,)),
    ("Южный рынок", "Катя", (9, 2), (8,), ()),
]


def demo_company(con) -> int:
    """Каждому гостю своя копия, гости не портят данные друг другу. Возвращает учётку проверяющего."""
    company = insert(con, "companies", name="Демо-сеть пекарен", is_demo=1, created_at=utcnow())
    checker = _demo_user(con, company, "Анна", service.CHECKER)
    template = service.create_template(con, company, "Пекарня, обычная проверка", CHECKLIST)
    for name, person, ages, *history in _POINTS:
        point = insert(con, "points", company_id=company, name=name, user_id=_demo_user(con, company, person, service.STAFF))
        for days, failed in zip(ages, history):
            _past_audit(con, company, point, template, days, failed)
    return checker


def _demo_user(con, company: int, name: str, role: str) -> int:
    """Без пароля: в демо учётку меняют кнопкой, а обычный вход такую не пустит."""
    return insert(con, "users", company_id=company, name=name, role=role, email=service.token() + "@demo.invalid",
                  password_hash="", created_at=utcnow())


def forget_old_demos(con, days: int = 7) -> None:
    """Копии гостей не копятся: через неделю демо удаляется вместе с фото."""
    border = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    old = "SELECT id FROM companies WHERE is_demo=1 AND created_at<?"
    names = [r["filename"] for r in con.execute(f"SELECT filename FROM photos WHERE company_id IN ({old})", (border,))]
    con.execute(f"DELETE FROM companies WHERE id IN ({old})", (border,))
    for name in names:
        (config.DATA_DIR / "photos" / name).unlink(missing_ok=True)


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
    audit = con.execute("SELECT a.*, p.tz, p.user_id FROM audits a JOIN points p ON p.id=a.point_id WHERE a.id=?",
                        (audit_id,)).fetchone()
    service.complete(con, audit, service.local_now(audit["tz"]).replace(hour=12) - timedelta(days=days))
    when = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    con.execute("UPDATE audits SET started_at=?, finished_at=?, sent_at=? WHERE id=?", (when, when, when, audit_id))
    if days > 5:
        con.execute("UPDATE tasks SET status='closed', closed_at=? WHERE audit_item_id IN "
                    "(SELECT id FROM audit_items WHERE audit_id=?)", (when, audit_id))
