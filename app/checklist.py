"""Чек-лист сети: рассказ владельца, черновик, правка, сохранение. Пока черновик не сохранён, проверки идут по прежнему списку."""
import json
import sqlite3

from . import config, drafter, service
from .bakery import CHECKLIST, CHECKLIST_NAME
from .catalog import BASE, BY_KEY, DANGER, FEATURES, ITEMS, MINOR, RENAMED, SECTIONS, SERIOUS
from .db import insert, lock, utcnow
from .service import ServiceError

MAX_ITEMS = 60
AT_START = {"workshop": {"has": True, "quote": ""}}  # готовый чек-лист рассчитан на пекарню, где пекут
_COLUMNS = "key,section,question,points,need_photo,critical,kind,task_title"


def find(con, company_id: int, status: str) -> sqlite3.Row | None:
    return con.execute("SELECT * FROM templates WHERE company_id=? AND status=? ORDER BY id LIMIT 1", (company_id, status)).fetchone()


def rows(con, template_id: int) -> list[sqlite3.Row]:
    return con.execute("SELECT * FROM template_items WHERE template_id=? ORDER BY pos, id", (template_id,)).fetchall()


def is_standard(con, template_id: int) -> bool:
    """Это готовый чек-лист слово в слово: владелец нажал «Сохранить», но ничего не поменял."""
    parts = ("section", "question", "points", "need_photo", "critical", "kind")
    return sorted(tuple(r[p] for p in parts) for r in rows(con, template_id)) == sorted(tuple(i[p] for p in parts) for i in CHECKLIST)


def features(template: sqlite3.Row) -> dict[str, dict]:
    return json.loads(template["features"]) or dict(AT_START)


def begin(con, company_id: int) -> sqlite3.Row:
    """Черновик у сети один. Начинается с копии того, по чему проверяют сейчас."""
    lock(con)
    draft = find(con, company_id, "draft")
    if draft:
        return draft
    ready = find(con, company_id, "ready")
    if not ready:
        return _get(con, service.create_template(con, company_id, CHECKLIST_NAME, CHECKLIST, "draft"))
    draft_id = insert(con, "templates", company_id=company_id, name=ready["name"], status="draft", created_at=utcnow(),
                      about=ready["about"], features=ready["features"], missing=ready["missing"])
    con.execute(f"INSERT INTO template_items(template_id,pos,{_COLUMNS}) SELECT ?,pos,{_COLUMNS} FROM template_items "
                "WHERE template_id=? ORDER BY pos", (draft_id, ready["id"]))
    return _get(con, draft_id)


def _get(con, template_id: int) -> sqlite3.Row:
    return con.execute("SELECT * FROM templates WHERE id=?", (template_id,)).fetchone()


# --- рассказ владельца ---

def describe(con, company_id: int, about: str) -> str:
    """Возвращает, что сказать владельцу, если ИИ не помог. Пока ИИ думает, база свободна."""
    about = about.replace("\r\n", "\n").strip()  # браузер считает перевод строки за один знак, а присылает два
    if len(about) < 10:
        raise ServiceError("Напишите хотя бы пару слов о своих пекарнях")
    if len(about) > drafter.MAX_ABOUT:
        raise ServiceError(f"Слишком длинно. Уложитесь в {drafter.MAX_ABOUT} знаков")
    answer, trouble = _answer(con, company_id, about)
    draft = begin(con, company_id)
    con.execute("UPDATE templates SET about=? WHERE id=?", (about, draft["id"]))
    if answer:
        by_hand = {key: f for key, f in features(draft).items() if not f["quote"]}  # отметил сам, в рассказе этого может и не быть
        _switch(con, draft, AT_START | by_hand | answer["features"])
        con.execute("UPDATE templates SET missing=? WHERE id=?", (json.dumps(answer["missing"], ensure_ascii=False), draft["id"]))
    return trouble


def _answer(con, company_id: int, about: str) -> tuple[dict | None, str]:
    by_hand = "Отметьте сами, что у вас есть, пункты добавятся"
    if not drafter.enabled():
        return None, by_hand
    # тот же рассказ второй раз не читаем: ответ будет тем же и бесплатно
    known = con.execute("SELECT answer FROM ai_drafts WHERE company_id=? AND about=? AND model=? AND status='ok' ORDER BY id DESC LIMIT 1",
                        (company_id, about, drafter.VERSION)).fetchone()
    if known:
        return json.loads(known["answer"]), ""
    con.execute("BEGIN IMMEDIATE")
    if not service.ai_allowed(con, company_id):
        con.commit()
        return None, "На сегодня ИИ закончился. " + by_hand
    log_id = insert(con, "ai_drafts", company_id=company_id, about=about, model=drafter.VERSION, created_at=utcnow(), status="started")
    con.commit()
    got = drafter.ask(about)
    answer = {"features": got.features, "missing": got.missing}
    lock(con)
    con.execute("UPDATE ai_drafts SET status=?, answer=?, dropped=?, tokens_in=?, tokens_out=?, ms=? WHERE id=?",
                (got.status, json.dumps(answer, ensure_ascii=False), got.dropped, got.tokens_in, got.tokens_out, got.ms, log_id))
    return (answer, "") if got.status == "ok" else (None, "ИИ не ответил. " + by_hand)


# --- особенности ---

def set_feature(con, company_id: int, key: str, has: bool) -> None:
    if key not in BY_KEY:
        raise ServiceError("Такой особенности нет")
    draft = begin(con, company_id)
    now = features(draft)
    if now.get(key, {}).get("has", False) != has:
        _switch(con, draft, now | {key: {"has": has, "quote": ""}})


def _switch(con, draft: sqlite3.Row, new: dict[str, dict]) -> None:
    """Появилась особенность: её вопросы добавились. Пропала: ушли те, что владелец не правил. Остальное не трогаем."""
    was = features(draft)
    for feature in FEATURES:
        before, after = (f.get(feature.key, {}).get("has", False) for f in (was, new))
        if before == after:
            continue
        have = {r["key"]: r for r in rows(con, draft["id"])}
        for item in feature.items:
            if after and item.key not in have:
                _put(con, draft["id"], item.row())
            elif not after and item.key in have and untouched(have[item.key]):
                con.execute("DELETE FROM template_items WHERE id=?", (have[item.key]["id"],))
    con.execute("UPDATE templates SET features=? WHERE id=?", (json.dumps(new, ensure_ascii=False), draft["id"]))
    _arrange(con, draft["id"])


def untouched(row: sqlite3.Row) -> bool:
    return row["key"] in ITEMS and all(row[name] == value for name, value in ITEMS[row["key"]].row().items())


def _put(con, template_id: int, item: dict) -> None:
    if con.execute("SELECT COUNT(*) FROM template_items WHERE template_id=?", (template_id,)).fetchone()[0] >= MAX_ITEMS:
        raise ServiceError(f"В чек-листе до {MAX_ITEMS} пунктов")
    insert(con, "template_items", template_id=template_id, pos=10_000, **{k: int(v) if isinstance(v, bool) else v for k, v in item.items()})


def _arrange(con, template_id: int) -> None:
    """Вопросы одного раздела идут подряд: проверяющий не бегает из зала в цех и обратно."""
    order = {name: n for n, name in enumerate(SECTIONS)}
    for pos, row in enumerate(sorted(rows(con, template_id), key=lambda r: (order.get(r["section"], 99), r["pos"], r["id"])), 1):
        con.execute("UPDATE template_items SET pos=? WHERE id=?", (pos, row["id"]))


# --- правка вопросов ---

def item_of(con, company_id: int, item_id: int) -> sqlite3.Row | None:
    return con.execute("SELECT i.*, t.status FROM template_items i JOIN templates t ON t.id=i.template_id WHERE i.id=? AND t.company_id=?",
                       (item_id, company_id)).fetchone()


def _in_draft(con, company_id: int, item: sqlite3.Row) -> tuple[sqlite3.Row, sqlite3.Row]:
    """Вопрос открыли из сохранённого списка: находим его копию в черновике."""
    draft = begin(con, company_id)
    if item["template_id"] == draft["id"]:
        return draft, item
    same = [r for r in rows(con, draft["id"]) if r["question"] == item["question"]]
    if not same:
        raise ServiceError("Этот пункт уже поменяли, посмотрите черновик")
    return draft, same[0]


def origin(item):
    """Откуда пункт. Переписали его под себя, значит на санитарные правила уже не ссылаемся."""
    base = ITEMS.get(item["key"])
    return base if base and base.question == RENAMED.get(item["question"], item["question"]) else None


def to_do(question: str) -> str:
    """Свой пункт описывает, как должно быть. В задаче пишем, что этого нет."""
    name = any(c.isupper() for c in question.split()[0][1:])  # QR-код, ЕГАИС, Wi-Fi. «В зале» это не имя
    return "Не выполнено: " + (question if name else question[0].lower() + question[1:])


def save_item(con, company_id: int, item: sqlite3.Row | None, question: str, section: str, points: int, need_photo: bool, expiry: bool, said: str = "") -> None:
    question = " ".join(question.split())
    if not question:
        raise ServiceError("Напишите, что проверить")
    if len(question) > 140:
        raise ServiceError("Пункт до 140 знаков, иначе не поместится на карточке")
    if points not in (MINOR, SERIOUS, DANGER) or section not in SECTIONS:
        raise ServiceError("Выберите раздел и цену нарушения")
    draft, old = _in_draft(con, company_id, item) if item else (begin(con, company_id), None)
    if any(r["question"].lower() == question.lower() and (not old or r["id"] != old["id"]) for r in rows(con, draft["id"])):
        raise ServiceError("Такой пункт уже есть")
    new = {"section": section, "question": question, "points": points, "need_photo": need_photo or expiry, "critical": points == DANGER,
           "kind": "expiry" if expiry else "plain"}
    if not old:
        _put(con, draft["id"], new | {"key": "", "task_title": to_do(question)})
        rest = [m for m in json.loads(draft["missing"]) if m != said]  # из этих слов владельца вопрос уже сделан
        con.execute("UPDATE templates SET missing=? WHERE id=?", (json.dumps(rest, ensure_ascii=False), draft["id"]))
    else:
        if old["question"] != question:
            base = ITEMS.get(old["key"])  # задача должна говорить о том же, о чём вопрос. Вернули наш вопрос, вернётся и наша задача
            new["task_title"] = base.task if base and base.question == question else to_do(question)
        con.execute(f"UPDATE template_items SET {', '.join(f'{k}=?' for k in new)} WHERE id=?",
                    (*(int(v) if isinstance(v, bool) else v for v in new.values()), old["id"]))
    _arrange(con, draft["id"])


def delete_item(con, company_id: int, item: sqlite3.Row) -> None:
    draft, item = _in_draft(con, company_id, item)
    if len(rows(con, draft["id"])) == 1:
        raise ServiceError("Последний пункт убрать нельзя")
    con.execute("DELETE FROM template_items WHERE id=?", (item["id"],))
    _arrange(con, draft["id"])


def restore(con, company_id: int, key: str) -> None:
    if key not in ITEMS:
        raise ServiceError("Такого пункта в базе нет")
    draft = begin(con, company_id)
    if key not in {r["key"] for r in rows(con, draft["id"])}:
        _put(con, draft["id"], ITEMS[key].row())
        _arrange(con, draft["id"])


# --- черновик целиком ---

def publish(con, company_id: int) -> None:
    """Номер списка не меняется: уже открытая страница «Начать проверку» продолжит работать."""
    lock(con)
    draft, ready = find(con, company_id, "draft"), find(con, company_id, "ready")
    if not draft:
        return  # второе нажатие
    if not ready:
        con.execute("UPDATE templates SET status='ready' WHERE id=?", (draft["id"],))
        service.event(con, company_id, "first_template")
    else:
        con.execute("DELETE FROM template_items WHERE template_id=?", (ready["id"],))
        con.execute("UPDATE template_items SET template_id=? WHERE template_id=?", (ready["id"], draft["id"]))
        con.execute("UPDATE templates SET about=?, features=?, missing=? WHERE id=?",
                    (draft["about"], draft["features"], draft["missing"], ready["id"]))
        con.execute("DELETE FROM templates WHERE id=?", (draft["id"],))
    if not is_standard(con, (ready or draft)["id"]):
        service.event(con, company_id, "own_checklist")


def discard(con, company_id: int) -> None:
    con.execute("DELETE FROM templates WHERE company_id=? AND status='draft'", (company_id,))


def reset(con, company_id: int) -> None:
    """Обратно к готовым 20 вопросам. Тоже через черновик: сразу ничего не пропадает."""
    lock(con)
    discard(con, company_id)
    draft = begin(con, company_id)
    service.save_items(con, draft["id"], CHECKLIST)
    con.execute("UPDATE templates SET about='', features='{}', missing='[]' WHERE id=?", (draft["id"],))


def overview(con, company_id: int) -> dict:
    """Всё для страницы: что добавилось, что под вопросом, что убрали."""
    draft, ready = find(con, company_id, "draft"), find(con, company_id, "ready")
    template = draft or ready or begin(con, company_id)
    now, items = features(template), rows(con, template["id"])
    old = {r["question"] for r in rows(con, ready["id"])} if ready else {i.question for i in BASE}
    owner_of = {i.key: f.key for f in FEATURES for i in f.items}

    def why(key: str) -> str:
        return now.get(owner_of.get(key, ""), {}).get("quote", "")

    def doubt(key: str) -> list[str] | None:
        """Владелец сказал, что этого нет. Сами вопрос не убираем, только спрашиваем."""
        needs = ITEMS[key].needs if key in ITEMS else ()
        if not needs or any(now.get(f, {}).get("has") is not False for f in needs):
            return None
        return [now[f]["quote"] for f in needs if now[f]["quote"]]

    shown = [dict(r) | {"why": why(r["key"]), "doubt": doubt(r["key"]), "base": origin(r)} for r in items]
    here = {r["key"] for r in items}
    return {
        "draft": draft is not None, "template": template, "items": shown, "total": len(items), "missing": json.loads(template["missing"]),
        "new": [i for i in shown if draft and i["question"] not in old and i["doubt"] is None],
        "doubts": [i for i in shown if i["doubt"] is not None],
        "gone": [i for i in BASE if i.key not in here],
        "features": [(f, now.get(f.key, {}).get("has", False)) for f in FEATURES],
        "sections": [(s, [i for i in shown if i["section"] == s]) for s in dict.fromkeys(i["section"] for i in shown)],
    }
