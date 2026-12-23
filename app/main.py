import hashlib
import sqlite3
import threading
from contextlib import asynccontextmanager
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Annotated
from urllib.parse import quote, unquote

from fastapi import APIRouter, Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as AnyHttpError

from . import backup, bakery, config, db, guard, photos, reader, scoring, security, service, task_rules
from .expiry import Label
from .pictures import picture

HERE = Path(__file__).parent
COOKIE = "sid"
SAID = "said"  # почему не получилось: показываем один раз на следующей странице
POLICY = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
          "font-src https://fonts.gstatic.com; img-src 'self' data: blob:; connect-src 'self'; form-action 'self'; "
          "base-uri 'none'; frame-ancestors 'none'")
view = Jinja2Templates(directory=HERE / "templates")


# номер меняется вместе со стилями и скриптами: после обновления телефон не покажет старые
VERSION = hashlib.sha256(b"".join(f.read_bytes() for f in sorted((HERE / "static").glob("*.*")))).hexdigest()[:8]


def url(path: str) -> str:
    return config.BASE_PATH + path + (f"?v={VERSION}" if path.startswith("/static/") else "")


def short_date(value: str | None) -> str:
    return datetime.fromisoformat(value).strftime("%d.%m.%Y") if value else ""


def short_time(value: str | None) -> str:
    return datetime.fromisoformat(value).strftime("%d.%m, %H:%M") if value else ""


view.env.globals.update(url=url, picture=picture, app_name=config.APP_NAME, weak=security.WEAK)
view.env.filters.update(day=short_date, moment=short_time)


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init()
    bakery.refresh_checklists()
    bakery.ready_network()
    stop = threading.Event()
    threading.Thread(target=backup.every_day, args=(stop,), daemon=True).start()
    yield
    stop.set()


app = FastAPI(title=config.APP_NAME, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None,
              redirect_slashes=False)  # такой переход собирает адрес из чужого заголовка Host
web = APIRouter()
# scope=function: запись в базу закончена до того, как браузер получит ответ
Db = Annotated[sqlite3.Connection, Depends(db.get_db, scope="function")]


HOME = {service.CHECKER: "/app", service.STAFF: "/my"}


Role = Annotated[str, Query(alias="as")]  # с какой половины первого экрана пришли, только для вида страницы


def said(request: Request) -> str:
    """Не из адреса страницы: иначе чужой человек пришлёт ссылку, где сервис говорит его словами."""
    return unquote(request.cookies.get(SAID, ""))


Said = Annotated[str, Depends(said)]


class GoTo(Exception):
    """Сюда нельзя: не вошёл или зашёл не в свою роль. Отправляем туда, где можно."""


def account(request: Request, con: Db) -> sqlite3.Row:
    who = security.session_account(con, request.cookies.get(COOKIE))
    if not who:
        raise GoTo("/login")
    return who


Account = Annotated[sqlite3.Row, Depends(account)]


def only(role: str):
    def check(who: Account) -> sqlite3.Row:
        if who["role"] != role:
            raise GoTo(HOME[who["role"]])
        return who
    return Annotated[sqlite3.Row, Depends(check)]


Company = only(service.CHECKER)  # компания, в которую вошёл проверяющий
Staff = only(service.STAFF)


def page(request: Request, name: str, /, status: int = 200, **data) -> HTMLResponse:
    response = view.TemplateResponse(request, name, data, status_code=status)
    if SAID in request.cookies:
        response.delete_cookie(SAID, path=config.BASE_PATH or "/")
    return response


def go(path: str, error: str = "") -> RedirectResponse:
    response = RedirectResponse(url(path), status_code=303)
    if error:
        response.set_cookie(SAID, quote(error[:500]), max_age=60, httponly=True, samesite="lax", secure=config.COOKIE_SECURE,
                            path=config.BASE_PATH or "/")
    return response


def refuse(con: sqlite3.Connection, path: str, error: Exception) -> RedirectResponse:
    """Действие не удалось: отменяем всё, что успели записать, и показываем причину."""
    con.rollback()
    return go(path, str(error))


def signed_in(con: sqlite3.Connection, user_id: int, role: str, path: str = "") -> RedirectResponse:
    response = go(path or HOME[role])
    response.set_cookie(COOKIE, security.open_session(con, user_id), max_age=security.SESSION_DAYS * 86400,
                        httponly=True, samesite="lax", secure=config.COOKIE_SECURE, path=config.BASE_PATH or "/")
    return response


def own(con: sqlite3.Connection, table: str, row_id: int, company_id: int) -> sqlite3.Row:
    """Чужое и несуществующее отвечают одинаково: 404."""
    row = con.execute(f"SELECT * FROM {table} WHERE id=? AND company_id=?", (row_id, company_id)).fetchone()
    if not row:
        raise HTTPException(404)
    return row


def own_item(con: sqlite3.Connection, audit_id: int, pos: int, company_id: int) -> tuple[sqlite3.Row, sqlite3.Row]:
    audit = own(con, "audits", audit_id, company_id)
    item = con.execute("SELECT * FROM audit_items WHERE audit_id=? AND pos=?", (audit_id, pos)).fetchone()
    if not item:
        raise HTTPException(404)
    return audit, item


def read_upload(photo: UploadFile | None) -> bytes:
    return photo.file.read(config.MAX_PHOTO_BYTES + 1) if photo and photo.filename else b""


# --- вход ---

@web.get("/health")
def health(con: Db):
    con.execute("SELECT 1")
    return {"status": "ok"}


@web.get("/")
def landing(request: Request):
    return page(request, "landing.html")


@web.get("/signup")
def signup_form(request: Request):
    return page(request, "auth.html", mode="signup")


@web.post("/signup")
def signup(request: Request, con: Db, company: Annotated[str, Form()], name: Annotated[str, Form()],
           email: Annotated[str, Form()], password: Annotated[str, Form()]):
    place, busy = guard.visitor(request), False
    try:
        if busy := not guard.SIGNUP_TRY.hit(place):
            raise service.ServiceError(guard.WAIT)
        if not company.strip():
            raise service.ServiceError("Напишите название сети")
        company_id = db.insert(con, "companies", name=company.strip()[:80], created_at=db.utcnow())
        user_id = service.add_checker(con, company_id, name, email, service.new_password(password))
        if busy := not guard.SIGNUP.hit(place):
            raise service.ServiceError(guard.WAIT)
    except service.ServiceError as error:
        con.rollback()
        return page(request, "auth.html", 429 if busy else 400, mode="signup", error=str(error), email=email, company_name=company, name=name)
    service.event(con, company_id, "signup")
    return signed_in(con, user_id, service.CHECKER, "/app/start")


@web.get("/login")
def login_form(request: Request, con: Db, role: Role = ""):
    who = security.session_account(con, request.cookies.get(COOKIE))
    return go(HOME[who["role"]]) if who else page(request, "auth.html", mode="login", role=role)


@web.post("/login")
def login(request: Request, con: Db, email: Annotated[str, Form()], password: Annotated[str, Form()], role: Role = ""):
    email, place = service.typed_login(email), guard.visitor(request)
    if not guard.login_allowed(email, place):
        return page(request, "auth.html", 429, mode="login", role=role, error=guard.WAIT, email=email)
    user = con.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    if not security.check_password(password, user["password_hash"] if user else security.NOBODY) or not user:
        return page(request, "auth.html", 400, mode="login", role=role, error="Логин или пароль не подходят" if role == service.STAFF else "Почта или пароль не подходят", email=email)
    guard.login_done(email, place)
    return signed_in(con, user["id"], user["role"])


@web.post("/logout")
def logout(request: Request, con: Db):
    security.close_session(con, request.cookies.get(COOKIE))
    response = go("/")
    response.delete_cookie(COOKIE, path=config.BASE_PATH or "/")
    return response


# --- кабинет ---

@web.get("/app/start")
def start_points(request: Request, con: Db, company: Company, error: Said):
    """Подключение новой сети: сначала пекарни, потом первая проверка."""
    return page(request, "start.html", company=company, points=service.point_list(con, company["id"]), error=error)


@web.post("/app/start/done")
def start_done(con: Db, company: Company, name: Annotated[str, Form()] = "", password: Annotated[str, Form()] = ""):
    if name.strip() or password:  # пекарню вписали и сразу нажали «Готово»: она не должна пропасть
        try:
            service.add_point(con, company["id"], name, service.new_password(password))
        except service.ServiceError as error:
            return refuse(con, "/app/start", error)
    db.lock(con)
    if not con.execute("SELECT 1 FROM templates WHERE company_id=?", (company["id"],)).fetchone():
        service.create_template(con, company["id"], bakery.CHECKLIST_NAME, bakery.CHECKLIST)
    return go("/app")


@web.get("/app")
def dashboard(request: Request, con: Db, company: Company, error: Said):
    templates = con.execute("SELECT * FROM templates WHERE company_id=? AND status='ready' ORDER BY id",
                            (company["id"],)).fetchall()
    unfinished = con.execute(
        "SELECT a.id, p.name FROM audits a JOIN points p ON p.id=a.point_id WHERE a.company_id=? AND a.finished_at IS NULL "
        "ORDER BY a.id DESC LIMIT 1", (company["id"],)).fetchone()
    points, work = service.summary(con, company["id"]), service.in_work(con, company["id"])
    if not points:
        return go("/app/start")
    return page(request, "dashboard.html", company=company, points=points, following=service.oldest(points),
                order=sorted(points, key=lambda p: p["audited"] or ""),
                unsent=[a for a in work if not a["sent_at"]], review=[a for a in work if a["review"]],
                templates=templates, unfinished=unfinished, error=error)


@web.post("/app/points")
def add_point(con: Db, company: Company, name: Annotated[str, Form()], password: Annotated[str, Form()],
              start: Annotated[bool, Form()] = False):
    try:
        point_id = service.add_point(con, company["id"], name, service.new_password(password))
    except service.ServiceError as error:
        return refuse(con, "/app/start" if start else "/app", error)
    return go("/app/start" if start else f"/app/points/{point_id}")


@web.post("/app/points/{point_id}/password")
def point_password(con: Db, company: Company, point_id: int, password: Annotated[str, Form()]):
    point = own(con, "point_list", point_id, company["id"])
    try:
        service.set_point_password(con, point, service.new_password(password))
    except service.ServiceError as error:
        return refuse(con, f"/app/points/{point_id}", error)
    return go(f"/app/points/{point_id}")


@web.post("/app/templates/bakery")
def add_bakery_template(con: Db, company: Company):
    db.lock(con)
    if not con.execute("SELECT 1 FROM templates WHERE company_id=?", (company["id"],)).fetchone():
        service.create_template(con, company["id"], bakery.CHECKLIST_NAME, bakery.CHECKLIST)
    return go("/app")


@web.get("/app/points/{point_id}")
def point_page(request: Request, con: Db, company: Company, point_id: int, error: Said):
    point = own(con, "point_list", point_id, company["id"])
    audits = con.execute("SELECT * FROM audits WHERE point_id=? AND finished_at IS NOT NULL ORDER BY finished_at DESC, id DESC",
                         (point_id,)).fetchall()
    tasks = con.execute("SELECT * FROM task_list WHERE point_id=? ORDER BY status DESC, due_at", (point_id,)).fetchall()
    templates = con.execute("SELECT * FROM templates WHERE company_id=? AND status='ready'", (company["id"],)).fetchall()
    fixed = {a["id"]: service.with_fixes(con, a["id"], accepted_only=True).score for a in audits}
    return page(request, "point.html", company=company, point=point, audits=audits, fixed=fixed, templates=templates, error=error,
                tasks=[with_overdue(t, point["tz"]) for t in tasks])


def with_overdue(task: sqlite3.Row, tz: str) -> dict:
    late = task_rules.overdue(task["status"], datetime.fromisoformat(task["due_at"]), service.local_now(tz))
    return {**dict(task), "overdue": late}


# --- проверка ---

@web.post("/app/audits")
def start(con: Db, company: Company, point_id: Annotated[int, Form()], template_id: Annotated[int, Form()]):
    try:
        audit_id = service.start_audit(con, company["id"], point_id, template_id)
    except service.ServiceError as error:
        return refuse(con, "/app", error)
    return go(f"/app/audits/{audit_id}/1")


@web.get("/app/audits/{audit_id}/finish")
def finish_page(request: Request, con: Db, company: Company, audit_id: int, error: Said):
    audit = own(con, "audits", audit_id, company["id"])
    if audit["finished_at"]:
        return go(f"/app/audits/{audit_id}/result")
    rows = service.items(con, audit_id)
    left = dict(scoring.problems(service.for_scoring(rows)))
    return page(request, "finish.html", company=company, audit=audit, items=rows, left=left, error=error)


@web.post("/app/audits/{audit_id}/finish")
def finish(con: Db, company: Company, audit_id: int):
    audit = own(con, "audits", audit_id, company["id"])
    try:
        service.finish_audit(con, audit_id)
    except service.ServiceError as error:
        return refuse(con, f"/app/audits/{audit_id}/finish", error)
    return go(f"/app/audits/{audit_id}/result")


@web.get("/app/audits/{audit_id}/result")
def result(request: Request, con: Db, company: Company, audit_id: int, error: Said):
    """Три состояния: отправить замечания, проверка закончена, всё исправлено и принято."""
    audit = own(con, "audits", audit_id, company["id"])
    if not audit["finished_at"]:
        return go(f"/app/audits/{audit_id}/finish")
    point = own(con, "point_list", audit["point_id"], company["id"])
    tasks = [with_overdue(t, point["tz"]) for t in
             con.execute("SELECT * FROM task_list WHERE audit_id=? ORDER BY due_at, id", (audit_id,))]
    return page(request, "result.html", company=company, audit=audit, point=point, tasks=tasks, error=error,
                now_score=service.with_fixes(con, audit_id, accepted_only=True).score)


@web.post("/app/audits/{audit_id}/send")
def send(con: Db, company: Company, audit_id: int):
    try:
        service.send(con, own(con, "audits", audit_id, company["id"]))
    except service.ServiceError as error:
        return refuse(con, f"/app/audits/{audit_id}/result", error)
    return go(f"/app/audits/{audit_id}/result")


@web.post("/app/audits/{audit_id}/link")
def change_link(con: Db, company: Company, audit_id: int):
    """Отчёт ушёл не тому: старая ссылка перестаёт открываться."""
    own(con, "audits", audit_id, company["id"])
    link = service.token()
    con.execute("UPDATE audits SET report_token=? WHERE id=?", (link, audit_id))
    return go(f"/r/{link}")


@web.get("/app/audits/{audit_id}/review")
def review(con: Db, company: Company, audit_id: int):
    """Подтверждение идёт подряд: показали одно исправление, за ним следующее."""
    own(con, "audits", audit_id, company["id"])
    task = con.execute("SELECT id FROM task_list WHERE audit_id=? AND status='review' ORDER BY id LIMIT 1", (audit_id,)).fetchone()
    return go(f"/app/tasks/{task['id']}" if task else f"/app/audits/{audit_id}/result")


@web.get("/app/audits/{audit_id}/{pos}")
def question(request: Request, con: Db, company: Company, audit_id: int, pos: int, error: Said):
    audit, item = own_item(con, audit_id, pos, company["id"])
    if audit["finished_at"]:
        return go(f"/app/audits/{audit_id}/result")
    point = own(con, "point_list", audit["point_id"], company["id"])
    total = con.execute("SELECT COUNT(*) FROM audit_items WHERE audit_id=?", (audit_id,)).fetchone()[0]
    pics = con.execute("SELECT * FROM photos WHERE audit_item_id=? ORDER BY id", (item["id"],)).fetchall()
    reads = con.execute("SELECT * FROM expiry_reads WHERE audit_item_id=? ORDER BY id", (item["id"],)).fetchall()
    pending = pics[-1] if pics and pics[-1]["id"] not in {r["photo_id"] for r in reads} else None
    tried = con.execute("SELECT * FROM ai_reads WHERE photo_id=?", (pics[-1]["id"],)).fetchone() if pics else None
    now = service.local_now(point["tz"])
    due = datetime.fromisoformat(item["due_at"]) if item["due_at"] else service.default_due(con, item, now)
    evening = datetime.combine(now.date(), time(20))
    quick = [(name, evening + timedelta(days=days)) for name, days in (("Сегодня", 0), ("Завтра", 1), ("3 дня", 3))]
    following = con.execute("SELECT * FROM audit_items WHERE audit_id=? AND pos=?", (audit_id, pos + 1)).fetchone()
    return page(request, "question.html", company=company, audit=audit, item=item, point=point, total=total,
                photos=pics, reads=reads, following=following, error=error,
                pending=pending, tried=tried, scan=bool(item["kind"] == "expiry" and pending and not tried and reader.enabled()),
                due=due, now=now, quick=[(name, at) for name, at in quick if at > now])


@web.post("/app/audits/{audit_id}/{pos}")
def answer(con: Db, company: Company, audit_id: int, pos: int, answer: Annotated[str, Form()],
           comment: Annotated[str, Form()] = "", photo: Annotated[UploadFile | None, File()] = None,
           due_at: Annotated[str, Form()] = ""):
    audit, item = own_item(con, audit_id, pos, company["id"])
    point = own(con, "point_list", audit["point_id"], company["id"])
    saved = None
    try:
        if (data := read_upload(photo)) and not audit["finished_at"]:  # фото первым: пока его сжимаем, база свободна
            saved = photos.save(con, company["id"], data, audit_item_id=item["id"])
        service.set_answer(con, item, answer, comment)
        if answer == scoring.NO:
            service.set_task(con, item, due_at, service.local_now(point["tz"]))
    except (service.ServiceError, photos.PhotoError) as error:
        if saved:
            photos.drop(con, saved)
        return refuse(con, f"/app/audits/{audit_id}/{pos}", error)
    # всё отвечено, значит человек вернулся поправить один пункт: остальные второй раз не показываем
    more = con.execute("SELECT 1 FROM audit_items WHERE audit_id=? AND answer IS NULL", (audit_id,)).fetchone()
    last = con.execute("SELECT MAX(pos) FROM audit_items WHERE audit_id=?", (audit_id,)).fetchone()[0]
    return go(f"/app/audits/{audit_id}/{pos + 1}" if more and pos < last else f"/app/audits/{audit_id}/finish")


@web.post("/app/audits/{audit_id}/{pos}/photo")
def add_photo(con: Db, company: Company, audit_id: int, pos: int, photo: Annotated[UploadFile | None, File()] = None):
    audit, item = own_item(con, audit_id, pos, company["id"])
    here = f"/app/audits/{audit_id}/{pos}"
    if audit["finished_at"]:
        return go(here)
    try:
        photos.save(con, company["id"], read_upload(photo), audit_item_id=item["id"])
    except photos.PhotoError as error:
        return refuse(con, here, error)
    return go(here)


@web.post("/app/audits/{audit_id}/{pos}/photo/{photo_id}/delete")
def delete_photo(con: Db, company: Company, audit_id: int, pos: int, photo_id: int):
    audit, item = own_item(con, audit_id, pos, company["id"])
    row = con.execute("SELECT * FROM photos WHERE id=? AND audit_item_id=?", (photo_id, item["id"])).fetchone()
    if row and not audit["finished_at"]:
        con.execute("UPDATE expiry_reads SET photo_id=NULL WHERE photo_id=?", (photo_id,))
        con.execute("DELETE FROM photos WHERE id=?", (photo_id,))
        con.commit()
        (config.DATA_DIR / "photos" / row["filename"]).unlink(missing_ok=True)
    return go(f"/app/audits/{audit_id}/{pos}")


@web.post("/app/audits/{audit_id}/{pos}/read")
def read_date(con: Db, company: Company, audit_id: int, pos: int):
    """ИИ читает последнее фото. Без ключа или при сбое остаётся ручной ввод."""
    audit, item = own_item(con, audit_id, pos, company["id"])
    here = f"/app/audits/{audit_id}/{pos}"
    photo = con.execute("SELECT * FROM photos WHERE audit_item_id=? ORDER BY id DESC LIMIT 1", (item["id"],)).fetchone()
    if photo and item["kind"] == "expiry" and reader.enabled():
        try:
            service.read_photo(con, company["id"], item, photo, own(con, "points", audit["point_id"], company["id"])["tz"])
        except service.ServiceError as error:
            return refuse(con, here, error)
    return go(here)


@web.post("/app/audits/{audit_id}/{pos}/expiry")
def add_expiry(con: Db, company: Company, audit_id: int, pos: int, product: Annotated[str, Form()] = "",
               use_by: Annotated[str, Form()] = ""):
    audit, item = own_item(con, audit_id, pos, company["id"])
    point = own(con, "point_list", audit["point_id"], company["id"])
    here = f"/app/audits/{audit_id}/{pos}"
    last = con.execute("SELECT MAX(id) FROM photos WHERE audit_item_id=?", (item["id"],)).fetchone()[0]
    try:
        service.add_expiry(con, item, point["tz"], product, Label(use_by=use_by or None), "person", last)
    except service.ServiceError as error:
        return refuse(con, here, error)
    return go(here)


@web.post("/app/audits/{audit_id}/{pos}/expiry/{read_id}/delete")
def delete_expiry(con: Db, company: Company, audit_id: int, pos: int, read_id: int):
    _, item = own_item(con, audit_id, pos, company["id"])
    try:
        service.remove_expiry(con, item, read_id)
    except service.ServiceError as error:
        return refuse(con, f"/app/audits/{audit_id}/{pos}", error)
    return go(f"/app/audits/{audit_id}/{pos}")


# --- открывается по ссылке, без входа ---

def by_token(con: sqlite3.Connection, table: str, column: str, value: str) -> sqlite3.Row:
    row = con.execute(f"SELECT * FROM {table} WHERE {column}=?", (value,)).fetchone()
    if not row:
        raise HTTPException(404)
    return row


@web.get("/r/{token}")
def report(request: Request, con: Db, token: str):
    audit = by_token(con, "audits", "report_token", token)
    if not audit["finished_at"]:
        raise HTTPException(404)
    point = con.execute("SELECT * FROM points WHERE id=?", (audit["point_id"],)).fetchone()
    who = security.session_account(con, request.cookies.get(COOKIE))
    mine = bool(who and who["id"] == audit["company_id"] and who["role"] == service.CHECKER)
    rows = service.items(con, audit["id"])
    pics, reads = {}, {}
    for p in con.execute("SELECT p.* FROM photos p JOIN audit_items i ON i.id=p.audit_item_id WHERE i.audit_id=?", (audit["id"],)):
        pics.setdefault(p["audit_item_id"], []).append(p)
    for r in con.execute("SELECT r.* FROM expiry_reads r JOIN audit_items i ON i.id=r.audit_item_id WHERE i.audit_id=?", (audit["id"],)):
        reads.setdefault(r["audit_item_id"], []).append(r)
    tasks = {t["audit_item_id"]: with_overdue(t, point["tz"]) for t in con.execute(
        "SELECT * FROM task_list WHERE audit_id=?", (audit["id"],))}
    return page(request, "report.html", mine=mine, audit=audit, point=point, items=rows, photos=pics, reads=reads, tasks=tasks,
                now_score=service.with_fixes(con, audit["id"], accepted_only=True).score)


def task_photos(con: sqlite3.Connection, task: sqlite3.Row) -> dict:
    return {"before": con.execute("SELECT * FROM photos WHERE audit_item_id=? ORDER BY id", (task["audit_item_id"],)).fetchall(),
            "after": con.execute("SELECT * FROM photos WHERE task_id=? ORDER BY id", (task["id"],)).fetchall()}


@web.get("/app/tasks/{task_id}")
def task_for_checker(request: Request, con: Db, company: Company, task_id: int, error: Said):
    """Проверяющий следит за задачей, принимает фото или возвращает. Исправляет её только пекарня."""
    task = own(con, "task_list", task_id, company["id"])
    point = own(con, "point_list", task["point_id"], company["id"])
    left = con.execute("SELECT COUNT(*) FROM task_list WHERE audit_id=? AND status='review'", (task["audit_id"],)).fetchone()[0]
    return page(request, "task.html", company=company, task=with_overdue(task, point["tz"]), point=point, error=error,
                left=left, **task_photos(con, task))


@web.post("/app/tasks/{task_id}/accept")
def accept_task(con: Db, company: Company, task_id: int):
    task = own(con, "task_list", task_id, company["id"])
    try:
        service.accept_task(con, task)
    except task_rules.TaskError as error:
        return refuse(con, f"/app/tasks/{task_id}", error)
    return go(f"/app/audits/{task['audit_id']}/review")


@web.post("/app/tasks/{task_id}/reopen")
def reopen_task(con: Db, company: Company, task_id: int, comment: Annotated[str, Form()] = ""):
    task = own(con, "task_list", task_id, company["id"])
    point = own(con, "point_list", task["point_id"], company["id"])
    try:
        service.reopen_task(con, task, comment, service.local_now(point["tz"]))
    except task_rules.TaskError as error:
        return refuse(con, f"/app/tasks/{task_id}", error)
    return go(f"/app/audits/{task['audit_id']}/review")


# --- пекарня: видит только отправленные ей замечания ---

def my_task(con: sqlite3.Connection, me: sqlite3.Row, task_id: int) -> sqlite3.Row:
    task = own(con, "task_list", task_id, me["id"])
    if task["account_id"] != me["user_id"] or not task["sent_at"]:
        raise HTTPException(404)
    return task


@web.get("/my")
def staff_home(request: Request, con: Db, me: Staff):
    return page(request, "staff_home.html", me=me, audits=service.in_work(con, me["id"], me["user_id"]))


@web.get("/my/audits/{audit_id}")
def staff_audit(request: Request, con: Db, me: Staff, audit_id: int):
    rows = con.execute("SELECT * FROM task_list WHERE audit_id=? AND account_id=? AND sent_at IS NOT NULL ORDER BY due_at, id",
                       (audit_id, me["user_id"])).fetchall()
    if not rows:
        raise HTTPException(404)
    audit = own(con, "audits", audit_id, me["id"])
    point = own(con, "point_list", audit["point_id"], me["id"])
    tasks = [with_overdue(t, point["tz"]) for t in rows]
    return page(request, "staff.html", me=me, audit=audit, point=point, tasks=tasks,
                todo=[t for t in tasks if t["status"] == task_rules.OPEN], now_score=service.with_fixes(con, audit_id).score)


@web.get("/my/tasks/{task_id}")
def staff_task(request: Request, con: Db, me: Staff, task_id: int, error: Said):
    task = my_task(con, me, task_id)
    if task["status"] != task_rules.OPEN:
        return go(f"/my/audits/{task['audit_id']}")
    point = own(con, "point_list", task["point_id"], me["id"])
    left = con.execute("SELECT COUNT(*) FROM task_list WHERE audit_id=? AND account_id=? AND status='open'",
                       (task["audit_id"], me["user_id"])).fetchone()[0]
    return page(request, "staff_task.html", me=me, task=with_overdue(task, point["tz"]), left=left, error=error,
                **task_photos(con, task))


@web.post("/my/tasks/{task_id}")
def staff_fixed(con: Db, me: Staff, task_id: int, photo: Annotated[UploadFile | None, File()] = None):
    task = my_task(con, me, task_id)
    if task["status"] != task_rules.OPEN:
        return go(f"/my/audits/{task['audit_id']}")
    try:
        photos.save(con, me["id"], read_upload(photo), task_id=task_id)
        service.submit_task(con, task)
    except (photos.PhotoError, task_rules.TaskError) as error:
        return refuse(con, f"/my/tasks/{task_id}", error)
    following = con.execute("SELECT id FROM task_list WHERE audit_id=? AND account_id=? AND status='open' ORDER BY due_at, id LIMIT 1",
                            (task["audit_id"], me["user_id"])).fetchone()
    return go(f"/my/tasks/{following['id']}" if following else f"/my/audits/{task['audit_id']}")


@web.get("/photo/{filename}")
def photo_file(con: Db, filename: str):
    """Имя файла случайное, 32 знака: открыть фото может только тот, кому его показали в отчёте или задаче."""
    row = by_token(con, "photos", "filename", filename)
    return FileResponse(config.DATA_DIR / "photos" / row["filename"], media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=86400"})


# --- ошибки ---

@app.exception_handler(GoTo)
def go_to(_: Request, place: GoTo):
    return go(str(place))


def sorry(request: Request, code: int, text: str = "") -> HTMLResponse:
    if code == 404:
        return page(request, "message.html", 404, title="Такой страницы нет", text="Проверьте ссылку или вернитесь на главную.")
    return page(request, "message.html", code, title="Не получилось", text=text or "Вернитесь на главную и попробуйте снова.")


@app.exception_handler(AnyHttpError)
def http_error(request: Request, error: AnyHttpError):
    return sorry(request, error.status_code)


@app.exception_handler(RequestValidationError)
def bad_request(request: Request, _: Exception):
    return sorry(request, 404 if request.method == "GET" else 400)


@app.exception_handler(OverflowError)
def huge_number(request: Request, _: Exception):
    return sorry(request, 404)  # номер длиннее, чем бывает в базе


@app.exception_handler(Exception)
def broken(request: Request, _: Exception):
    return sorry(request, 500, "Попробуйте ещё раз чуть позже.")


@app.middleware("http")
async def safe_headers(request: Request, call_next):
    refused = guard.refusal(request)
    response = sorry(request, *refused) if refused else await call_next(request)
    path = request.url.path.removeprefix(config.BASE_PATH)
    response.headers["Content-Security-Policy"] = POLICY
    if path != "/" and not path.startswith("/static/"):
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        response.headers.setdefault("Cache-Control", "no-store")  # общий планшет: после выхода «назад» ничего не покажет
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["X-Frame-Options"] = "DENY"
    return response


app.include_router(web, prefix=config.BASE_PATH)
if config.BASE_PATH:
    app.add_api_route(config.BASE_PATH, lambda: RedirectResponse(url("/")))
app.mount(config.BASE_PATH + "/static", StaticFiles(directory=HERE / "static"), name="static")
