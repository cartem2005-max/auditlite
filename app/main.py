import re
import sqlite3
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import bakery, config, db, photos, scoring, security, service, task_rules
from .expiry import Label

HERE = Path(__file__).parent
COOKIE = "sid"
view = Jinja2Templates(directory=HERE / "templates")


def url(path: str) -> str:
    return config.BASE_PATH + path


def short_date(value: str | None) -> str:
    return datetime.fromisoformat(value).strftime("%d.%m.%Y") if value else ""


def short_time(value: str | None) -> str:
    return datetime.fromisoformat(value).strftime("%d.%m, %H:%M") if value else ""


view.env.globals["url"] = url
view.env.filters.update(day=short_date, moment=short_time)


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init()
    yield


app = FastAPI(title="Проверка пекарен", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
web = APIRouter()
# scope=function: запись в базу закончена до того, как браузер получит ответ
Db = Annotated[sqlite3.Connection, Depends(db.get_db, scope="function")]


class NeedLogin(Exception):
    pass


def current_company(request: Request, con: Db) -> sqlite3.Row:
    company = security.session_company(con, request.cookies.get(COOKIE))
    if not company:
        raise NeedLogin
    return company


Company = Annotated[sqlite3.Row, Depends(current_company)]


def page(request: Request, name: str, status: int = 200, **data) -> HTMLResponse:
    return view.TemplateResponse(request, name, data, status_code=status)


def go(path: str, error: str = "") -> RedirectResponse:
    return RedirectResponse(url(path) + (f"?error={quote(error)}" if error else ""), status_code=303)


def signed_in(con: sqlite3.Connection, company_id: int) -> RedirectResponse:
    response = go("/app")
    response.set_cookie(COOKIE, security.open_session(con, company_id), max_age=security.SESSION_DAYS * 86400,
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
def signup(request: Request, con: Db, company: Annotated[str, Form()], email: Annotated[str, Form()],
           password: Annotated[str, Form()]):
    email = email.strip().lower()
    problem = ""
    if not company.strip():
        problem = "Напишите название сети"
    elif not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        problem = "Проверьте почту"
    elif len(password) < 8:
        problem = "Пароль от 8 знаков"
    elif con.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
        problem = "Такая почта уже есть, войдите"
    if problem:
        return page(request, "auth.html", 400, mode="signup", error=problem, email=email, company_name=company)
    company_id = db.insert(con, "companies", name=company.strip()[:80], created_at=db.utcnow())
    db.insert(con, "users", company_id=company_id, email=email, password_hash=security.hash_password(password),
              created_at=db.utcnow())
    service.event(con, company_id, "signup")
    return signed_in(con, company_id)


@web.get("/login")
def login_form(request: Request):
    return page(request, "auth.html", mode="login")


@web.post("/login")
def login(request: Request, con: Db, email: Annotated[str, Form()], password: Annotated[str, Form()]):
    user = con.execute("SELECT * FROM users WHERE email=?", (email.strip().lower(),)).fetchone()
    if not user or not security.check_password(password, user["password_hash"]):
        return page(request, "auth.html", 400, mode="login", error="Почта или пароль не подходят", email=email)
    return signed_in(con, user["company_id"])


@web.post("/demo")
def demo(con: Db):
    return signed_in(con, bakery.demo_company(con))


@web.post("/logout")
def logout(request: Request, con: Db):
    security.close_session(con, request.cookies.get(COOKIE))
    response = go("/")
    response.delete_cookie(COOKIE, path=config.BASE_PATH or "/")
    return response


# --- кабинет ---

@web.get("/app")
def dashboard(request: Request, con: Db, company: Company, error: str = ""):
    templates = con.execute("SELECT * FROM templates WHERE company_id=? AND status='ready' ORDER BY id",
                            (company["id"],)).fetchall()
    return page(request, "dashboard.html", company=company, points=service.summary(con, company["id"]),
                templates=templates, error=error)


@web.post("/app/points")
def add_point(con: Db, company: Company, name: Annotated[str, Form()], responsible: Annotated[str, Form()] = ""):
    if not name.strip():
        return go("/app", "Напишите название точки")
    db.insert(con, "points", company_id=company["id"], name=name.strip()[:80], responsible=responsible.strip()[:80])
    return go("/app")


@web.post("/app/templates/bakery")
def add_bakery_template(con: Db, company: Company):
    service.create_template(con, company["id"], "Пекарня, обычная проверка", bakery.CHECKLIST)
    return go("/app")


@web.get("/app/points/{point_id}")
def point_page(request: Request, con: Db, company: Company, point_id: int):
    point = own(con, "points", point_id, company["id"])
    audits = con.execute("SELECT * FROM audits WHERE point_id=? AND finished_at IS NOT NULL ORDER BY finished_at DESC, id DESC",
                         (point_id,)).fetchall()
    tasks = con.execute("SELECT * FROM tasks WHERE point_id=? ORDER BY status DESC, due_at", (point_id,)).fetchall()
    templates = con.execute("SELECT * FROM templates WHERE company_id=? AND status='ready'", (company["id"],)).fetchall()
    return page(request, "point.html", company=company, point=point, audits=audits, templates=templates,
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
        return go("/app", str(error))
    return go(f"/app/audits/{audit_id}/1")


@web.get("/app/audits/{audit_id}/finish")
def finish_page(request: Request, con: Db, company: Company, audit_id: int, error: str = ""):
    audit = own(con, "audits", audit_id, company["id"])
    if audit["finished_at"]:
        return go(f"/r/{audit['report_token']}")
    rows = service.items(con, audit_id)
    left = dict(scoring.problems(service.for_scoring(rows)))
    return page(request, "finish.html", audit=audit, items=rows, left=left, error=error)


@web.post("/app/audits/{audit_id}/finish")
def finish(con: Db, company: Company, audit_id: int):
    audit = own(con, "audits", audit_id, company["id"])
    try:
        service.finish_audit(con, audit_id)
    except service.ServiceError as error:
        return go(f"/app/audits/{audit_id}/finish", str(error))
    return go(f"/r/{audit['report_token']}")


@web.get("/app/audits/{audit_id}/{pos}")
def question(request: Request, con: Db, company: Company, audit_id: int, pos: int, error: str = ""):
    audit, item = own_item(con, audit_id, pos, company["id"])
    if audit["finished_at"]:
        return go(f"/r/{audit['report_token']}")
    point = own(con, "points", audit["point_id"], company["id"])
    total = con.execute("SELECT COUNT(*) FROM audit_items WHERE audit_id=?", (audit_id,)).fetchone()[0]
    pics = con.execute("SELECT * FROM photos WHERE audit_item_id=? ORDER BY id", (item["id"],)).fetchall()
    reads = con.execute("SELECT * FROM expiry_reads WHERE audit_item_id=? ORDER BY id", (item["id"],)).fetchall()
    return page(request, "question.html", audit=audit, item=item, point=point, total=total, photos=pics, reads=reads,
                error=error)


@web.post("/app/audits/{audit_id}/{pos}")
def answer(con: Db, company: Company, audit_id: int, pos: int, answer: Annotated[str, Form()],
           comment: Annotated[str, Form()] = ""):
    audit, item = own_item(con, audit_id, pos, company["id"])
    try:
        service.set_answer(con, item, answer, comment)
    except service.ServiceError as error:
        return go(f"/app/audits/{audit_id}/{pos}", str(error))
    last = con.execute("SELECT MAX(pos) FROM audit_items WHERE audit_id=?", (audit_id,)).fetchone()[0]
    return go(f"/app/audits/{audit_id}/{pos + 1}" if pos < last else f"/app/audits/{audit_id}/finish")


@web.post("/app/audits/{audit_id}/{pos}/photo")
def add_photo(con: Db, company: Company, audit_id: int, pos: int, photo: Annotated[UploadFile, File()]):
    audit, item = own_item(con, audit_id, pos, company["id"])
    here = f"/app/audits/{audit_id}/{pos}"
    if audit["finished_at"]:
        return go(here)
    try:
        photos.save(con, company["id"], read_upload(photo), audit_item_id=item["id"])
    except photos.PhotoError as error:
        return go(here, str(error))
    return go(here)


@web.post("/app/audits/{audit_id}/{pos}/expiry")
def add_expiry(con: Db, company: Company, audit_id: int, pos: int, product: Annotated[str, Form()] = "",
               use_by: Annotated[str, Form()] = ""):
    audit, item = own_item(con, audit_id, pos, company["id"])
    point = own(con, "points", audit["point_id"], company["id"])
    here = f"/app/audits/{audit_id}/{pos}"
    last = con.execute("SELECT MAX(id) FROM photos WHERE audit_item_id=?", (item["id"],)).fetchone()[0]
    try:
        service.add_expiry(con, item, point["tz"], product, Label(use_by=use_by or None), "person", last)
    except service.ServiceError as error:
        return go(here, str(error))
    return go(here)


@web.post("/app/audits/{audit_id}/{pos}/expiry/{read_id}/delete")
def delete_expiry(con: Db, company: Company, audit_id: int, pos: int, read_id: int):
    _, item = own_item(con, audit_id, pos, company["id"])
    try:
        service.remove_expiry(con, item, read_id)
    except service.ServiceError as error:
        return go(f"/app/audits/{audit_id}/{pos}", str(error))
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
    rows = service.items(con, audit["id"])
    pics, reads = {}, {}
    for p in con.execute("SELECT p.* FROM photos p JOIN audit_items i ON i.id=p.audit_item_id WHERE i.audit_id=?", (audit["id"],)):
        pics.setdefault(p["audit_item_id"], []).append(p)
    for r in con.execute("SELECT r.* FROM expiry_reads r JOIN audit_items i ON i.id=r.audit_item_id WHERE i.audit_id=?", (audit["id"],)):
        reads.setdefault(r["audit_item_id"], []).append(r)
    tasks = {t["audit_item_id"]: with_overdue(t, point["tz"]) for t in con.execute(
        "SELECT t.* FROM tasks t JOIN audit_items i ON i.id=t.audit_item_id WHERE i.audit_id=?", (audit["id"],))}
    mine = security.session_company(con, request.cookies.get(COOKIE))
    return page(request, "report.html", audit=audit, point=point, items=rows, photos=pics, reads=reads, tasks=tasks,
                level=scoring.level(audit["score"], bool(audit["critical_failed"])),
                mine=bool(mine and mine["id"] == audit["company_id"]))


@web.get("/t/{token}")
def task_page(request: Request, con: Db, token: str, error: str = ""):
    task = by_token(con, "tasks", "token", token)
    point = con.execute("SELECT * FROM points WHERE id=?", (task["point_id"],)).fetchone()
    before = con.execute("SELECT * FROM photos WHERE audit_item_id=? ORDER BY id", (task["audit_item_id"],)).fetchall()
    after = con.execute("SELECT * FROM photos WHERE task_id=? ORDER BY id", (task["id"],)).fetchall()
    mine = security.session_company(con, request.cookies.get(COOKIE))
    return page(request, "task.html", task=with_overdue(task, point["tz"]), point=point, before=before, after=after,
                error=error, mine=bool(mine and mine["id"] == task["company_id"]))


@web.post("/t/{token}")
def close_task(con: Db, token: str, photo: Annotated[UploadFile, File()]):
    task = by_token(con, "tasks", "token", token)
    try:
        if task["status"] == task_rules.CLOSED:
            raise task_rules.TaskError("Задача уже закрыта")
        photos.save(con, task["company_id"], read_upload(photo), task_id=task["id"])
        service.close_task(con, task)
    except (photos.PhotoError, task_rules.TaskError) as error:
        return go(f"/t/{token}", str(error))
    return go(f"/t/{token}")


@web.post("/app/tasks/{task_id}/reopen")
def reopen_task(con: Db, company: Company, task_id: int, comment: Annotated[str, Form()] = ""):
    task = own(con, "tasks", task_id, company["id"])
    point = own(con, "points", task["point_id"], company["id"])
    try:
        service.reopen_task(con, task, comment, service.local_now(point["tz"]))
    except task_rules.TaskError as error:
        return go(f"/t/{task['token']}", str(error))
    return go(f"/t/{task['token']}")


@web.get("/photo/{filename}")
def photo_file(con: Db, filename: str):
    """Имя файла случайное, 32 знака: открыть фото может только тот, у кого есть ссылка на отчёт или задачу."""
    row = by_token(con, "photos", "filename", filename)
    return FileResponse(config.DATA_DIR / "photos" / row["filename"], media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=86400"})


# --- ошибки ---

@app.exception_handler(NeedLogin)
def to_login(_: Request, __: NeedLogin):
    return go("/login")


@app.exception_handler(404)
def not_found(request: Request, _: Exception):
    return page(request, "message.html", 404, title="Такой страницы нет", text="Проверьте ссылку или вернитесь на главную.")


@app.middleware("http")
async def safe_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["X-Frame-Options"] = "DENY"
    return response


app.include_router(web, prefix=config.BASE_PATH)
app.mount(config.BASE_PATH + "/static", StaticFiles(directory=HERE / "static"), name="static")
