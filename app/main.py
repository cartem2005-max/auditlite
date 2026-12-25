import asyncio
import base64
import hashlib
import re
import secrets
import sqlite3
import threading
from contextlib import asynccontextmanager
from datetime import datetime, time, timedelta
from pathlib import Path
from time import monotonic as time_now
from typing import Annotated, BinaryIO
from urllib.parse import quote, unquote, urlsplit
from zoneinfo import ZoneInfo

from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as AnyHttpError
from starlette.requests import ClientDisconnect

from . import backup, bakery, catalog, checklist, config, db, drafter, guard, market, photos, reader, scoring, security, service, task_rules, telegram
from .expiry import BAD, Label
from .pictures import picture

HERE = Path(__file__).parent
COOKIE = "sid"
TICKET = "tg"  # кто открыл сервис из бота, пока он вводит пароль
BACK = "back"  # где человек был, когда его учётку закрыли: после входа вернём туда же
LEFT = "left"  # контакт из заявки: человек увидит его на следующей странице и заметит опечатку
SAID = "said"  # почему не получилось: показываем один раз на следующей странице
POLICY = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
          "font-src https://fonts.gstatic.com; img-src 'self' data: blob:; connect-src 'self'; form-action 'self'; "
          "base-uri 'none'; frame-ancestors 'none'")
view = Jinja2Templates(directory=HERE / "templates")


# номер меняется вместе со стилями и скриптами: после обновления телефон не покажет старые
VERSION = hashlib.sha256(b"".join(f.read_bytes() for f in sorted((HERE / "static").glob("*.*")))).hexdigest()[:8]


def url(path: str) -> str:
    return config.BASE_PATH + path + (f"?v={VERSION}" if path.startswith("/static/") else "")


def short_date(value: str | None, tz: str = "Europe/Moscow") -> str:
    """Моменты в базе по Гринвичу, сроки годности по местному. Первые переводим: ночью в Москве уже завтра."""
    if not value:
        return ""
    moment = datetime.fromisoformat(value)
    return (moment.astimezone(ZoneInfo(tz)) if moment.tzinfo else moment).strftime("%d.%m.%Y")


def short_time(value: str | None) -> str:
    return datetime.fromisoformat(value).strftime("%d.%m, %H:%M") if value else ""


view.env.globals.update(url=url, picture=picture, app_name=config.APP_NAME, weak=security.WEAK, bot_link=telegram.bot_link)
view.env.filters.update(day=short_date, moment=short_time)


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init()
    bakery.refresh_checklists()
    bakery.ready_network()
    stop = threading.Event()
    threading.Thread(target=backup.every_day, args=(stop,), daemon=True).start()
    threading.Thread(target=market.postman, args=(stop,), daemon=True).start()
    threading.Thread(target=bakery.every_hour, args=(stop,), daemon=True).start()
    if telegram.enabled():
        threading.Thread(target=telegram.postman, args=(stop,), daemon=True).start()
    yield
    stop.set()
    market.bell.set()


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
    def __init__(self, path: str, lost: str):
        super().__init__(path)
        self.lost = lost  # что сказать, если человек в этот момент что-то отправлял


def account(request: Request, con: Db) -> sqlite3.Row:
    who = security.session_account(con, request.cookies.get(COOKIE))
    if not who:
        raise GoTo("/login", "Вы вышли из учётки, последнее действие не сохранилось. Войдите снова")
    return who


Account = Annotated[sqlite3.Row, Depends(account)]


def only(role: str):
    def check(who: Account) -> sqlite3.Row:
        if who["role"] != role:
            raise GoTo(HOME[who["role"]], "В этом браузере уже вошли под другой учёткой, последнее действие не сохранилось")
        return who
    return Annotated[sqlite3.Row, Depends(check)]


Company = only(service.CHECKER)  # компания, в которую вошёл проверяющий
Staff = only(service.STAFF)


def page(request: Request, name: str, /, status: int = 200, **data) -> HTMLResponse:
    response = view.TemplateResponse(request, name, {"leads": bool(config.LEADS_OWNER)} | data, status_code=status)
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
    return go("/app" if isinstance(error, service.Gone) else path, str(error))


def signed_in(con: sqlite3.Connection, user_id: int, role: str, path: str = "", chat_id: int | None = None) -> RedirectResponse:
    response = go(path or HOME[role])
    response.set_cookie(COOKIE, security.open_session(con, user_id, chat_id), max_age=security.SESSION_DAYS * 86400,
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


def read_upload(photo: UploadFile | None) -> BinaryIO | bytes:
    return photo.file if photo and photo.filename and photo.size else b""


# --- вход ---

@web.get("/health")
def health(con: Db):
    """Бот может лежать, когда сам сервис жив, поэтому его состояние отдельно. Это поле раз в 10 минут читает сторож в n8n."""
    con.execute("SELECT 1")
    return ({"status": "ok"} | ({"telegram": telegram.state.trouble or "ok"} if telegram.enabled() else {})
            | ({"disk": "мало места, фото не принимаем"} if photos.full() else {}))


@web.get("/")
def site(request: Request):
    """Реклама ведёт только к заявке. Вход в сервис живёт отдельно, на /enter.

    Новых людей зовём в бота, только когда на /privacy написано, кому они пишут."""
    today = service.local_now("Europe/Moscow").date()
    return page(request, "site.html", day=lambda shift: f"{today + timedelta(days=shift):%d.%m}", year=lambda shift: f"{today + timedelta(days=shift):%d.%m.%y}", quiz=market.QUIZ, features=market.FEATURES, base=len(catalog.BASE), sizes=market.SIZES,
                leads=bool(config.LEADS_OWNER), bot=config.TG_BOT_NAME if config.LEADS_OWNER else "")


@web.get("/enter")
def enter(request: Request):
    today = service.local_now("Europe/Moscow").date()
    return page(request, "enter.html", day=lambda shift: f"{today + timedelta(days=shift):%d.%m}")


# --- заявка с сайта ---

@web.post("/step", status_code=204)
def step(request: Request, con: Db, name: Annotated[str, Form()], source: Annotated[str, Form()] = ""):
    """Шаг воронки присылает сама страница: роботы скриптов почти не запускают. Своих, кто уже вошёл, не считаем."""
    place = guard.visitor(request)
    if COOKIE not in request.cookies and guard.STEP_ANY.hit(place):
        market.step(con, name, source, place)
    return Response(status_code=204)


def leads_open() -> None:
    if not config.LEADS_OWNER:  # человек должен видеть, кому отдаёт контакт
        raise HTTPException(404)


@web.get("/request", dependencies=[Depends(leads_open)])
def request_form(request: Request):
    return page(request, "request.html", sizes=market.SIZES)


@web.post("/request", dependencies=[Depends(leads_open)])
def request_save(request: Request, con: Db, after: BackgroundTasks, name: Annotated[str, Form()] = "", contact: Annotated[str, Form()] = "",
                 size: Annotated[str, Form()] = "", agree: Annotated[bool, Form()] = False, source: Annotated[str, Form()] = "",
                 site: Annotated[str, Form()] = ""):
    if site:  # поле спрятано, его заполняют только роботы
        return go("/request/done")
    busy = not guard.LEAD.hit(guard.visitor(request))
    try:
        if busy:
            raise service.ServiceError(guard.WAIT_HOUR)
        kept = market.add_lead(con, name, contact, size, agree, source)
    except service.ServiceError as error:
        return page(request, "request.html", 429 if busy else 400, sizes=market.SIZES, error=str(error), name=name[:80], contact=contact[:80], size=size, agree=agree)
    after.add_task(market.bell.set)  # к этому моменту заявка уже записана
    response = go("/request/done")
    response.set_cookie(LEFT, quote(kept), max_age=600, httponly=True, samesite="lax", secure=config.COOKIE_SECURE, path=config.BASE_PATH or "/")
    return response


@web.get("/request/done", dependencies=[Depends(leads_open)])
def request_done(request: Request):
    left = unquote(request.cookies.get(LEFT, ""))[:80]
    if not left:  # открыли адрес, а заявку не оставляли
        return go("/request")
    return page(request, "message.html", title="Заявка у нас", text=f"Напишем или позвоним: {left}", fix="/request")


@web.get("/privacy", dependencies=[Depends(leads_open)])
def privacy(request: Request):
    return page(request, "privacy.html", owner=config.LEADS_OWNER, days=market.KEEP_DAYS, bot=config.TG_BOT_NAME)


def typed_password(request: Request) -> bytes:
    """Пароль из окна браузера. Разбираем сами: готовый разбор не понимает логин, набранный по-русски."""
    kind, _, coded = request.headers.get("authorization", "").partition(" ")
    try:
        return base64.b64decode(coded).partition(b":")[2] if kind.lower() == "basic" else b""
    except ValueError:
        return b""


@web.get("/numbers")
def numbers(request: Request, con: Db):
    if not config.NUMBERS_PASSWORD:
        raise HTTPException(404)
    password, place = typed_password(request), guard.visitor(request)
    if password:
        if not guard.NUMBERS.hit(place):
            return sorry(request, 429, guard.WAIT)
        if secrets.compare_digest(password, config.NUMBERS_PASSWORD.encode()):
            guard.NUMBERS.forget(place)
            return page(request, "numbers.html", **market.numbers(con))
    return Response("Нужен пароль", 401, {"WWW-Authenticate": 'Basic realm="numbers", charset="UTF-8"'}, "text/plain")


@web.get("/signup")
def signup_form(request: Request):
    return page(request, "auth.html", mode="signup")


@web.post("/signup")
def signup(request: Request, con: Db, company: Annotated[str, Form()], name: Annotated[str, Form()],
           email: Annotated[str, Form()], password: Annotated[str, Form()]):
    place, busy = guard.visitor(request), False
    try:
        if busy := not guard.SIGNUP_TRY.hit(place):
            raise service.ServiceError(guard.WAIT_HOUR)
        if not company.strip():
            raise service.ServiceError("Напишите название пекарни или сети")
        secret = security.hash_password(service.new_password(password))  # до первой записи, иначе остальные ждут базу
        company_id = db.insert(con, "companies", name=company.strip()[:80], created_at=db.utcnow())
        user_id = service.add_checker(con, company_id, name, email, password, secret)
        if busy := not guard.SIGNUP.hit(place):
            raise service.ServiceError(guard.WAIT_HOUR)
    except service.ServiceError as error:
        con.rollback()
        return page(request, "auth.html", 429 if busy else 400, mode="signup", error=str(error), email=email, company_name=company, name=name)
    service.event(con, company_id, "signup")
    return signed_in(con, user_id, service.CHECKER, "/tg/connect" if ticket_of(request) else "/app/start")


@web.get("/login")
def login_form(request: Request, con: Db, error: Said, role: Role = ""):
    who = security.session_account(con, request.cookies.get(COOKIE))
    if who:
        other = role in HOME and role != who["role"]
        return go(HOME[who["role"]], error or (f"Вы уже вошли: {who['user_name']}. Чтобы войти под другой учёткой, сначала выйдите" if other else ""))
    return page(request, "auth.html", mode="login", role=role, error=error)


@web.post("/login")
def login(request: Request, con: Db, email: Annotated[str, Form()], password: Annotated[str, Form()], role: Role = ""):
    typed = email.strip().lower()
    email, place = service.typed_login(email), guard.visitor(request)
    if not guard.login_allowed(email, place, email in (bakery.READY_CHECKER, bakery.READY_STAFF)):
        return page(request, "auth.html", 429, mode="login", role=role, error=guard.WAIT, email=email)
    user = con.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    secret = user["password_hash"] if user else security.NOBODY
    fits = security.check_password(password, secret) or (password != password.strip() and security.check_password(password.strip(), secret))
    if not fits or not user:
        error = "Логин или пароль не подходят. Логин наберите точно, как прислал управляющий" if role == service.STAFF else "Почта или пароль не подходят"
        if email != typed:  # пекарен с таким названием может быть несколько, у каждой свой логин
            error = "Не подходит. Вместо названия наберите логин латинскими буквами, его даёт управляющий"
        return page(request, "auth.html", 400, mode="login", role=role, error=error, email=email)
    guard.login_done(email, place)
    response = signed_in(con, user["id"], user["role"], "/tg/connect" if ticket_of(request) else inside(request.cookies.get(BACK, ""), user["role"]))
    response.delete_cookie(BACK, path=config.BASE_PATH or "/")
    return response


@web.post("/logout")
def logout(request: Request, con: Db):
    telegram.unlink(con, security.session_chat(con, request.cookies.get(COOKIE)))  # вышли в самом Telegram: туда больше не пишем
    security.close_session(con, request.cookies.get(COOKIE))
    response = go("/enter")
    response.delete_cookie(COOKIE, path=config.BASE_PATH or "/")
    return response


# --- вход из бота ---

def ticket_of(request: Request) -> dict | None:
    return telegram.unpack(request.cookies.get(TICKET)) if telegram.enabled() else None


def bot_on() -> None:
    if not telegram.enabled():
        raise HTTPException(404)


def inside(path: str, role: str) -> str:
    """Куда вела кнопка в сообщении. Только свои страницы и только своей роли."""
    return path if re.fullmatch(HOME[role] + r"(/[a-z0-9]+)*", path) else HOME[role]


@web.get("/tg", dependencies=[Depends(bot_on)])
def tg_page(request: Request, to: str = ""):
    """Кто открыл, Telegram кладёт в адрес после решётки, до сервера это доходит только через скрипт страницы."""
    return page(request, "tg.html", to=to[:100])


@web.post("/tg", dependencies=[Depends(bot_on)])
def tg_open(request: Request, con: Db, data: Annotated[str, Form()] = "", to: Annotated[str, Form()] = ""):
    who = telegram.person(data)
    if not who:
        return go("/login", "Telegram не подтвердил, кто вы. Закройте окно и нажмите «Открыть» в боте ещё раз")
    me, mine = security.session_account(con, request.cookies.get(COOKIE)), telegram.owner(con, who["id"])
    if mine and not me:
        return signed_in(con, mine["id"], mine["role"], inside(to, mine["role"]), who["id"])
    if mine:  # уже вошли. Если под другой учёткой, молча не переключаем
        return go(inside(to, me["role"]) if mine["id"] == me["user_id"] else HOME[me["role"]])
    response = go("/tg/connect" if me else "/signup" if to == "/signup" else "/enter")  # новых бот ведёт сразу к регистрации
    response.set_cookie(TICKET, telegram.pack(who, to[:100]), max_age=telegram.FRESH, httponly=True, samesite="lax",
                        secure=config.COOKIE_SECURE, path=config.BASE_PATH or "/")
    return response


@web.get("/tg/connect", dependencies=[Depends(bot_on)])
def tg_ask(request: Request, me: Account):
    """Спрашиваем и показываем имя: по чужой ссылке сюда мог попасть чужой Telegram."""
    who = ticket_of(request)
    return page(request, "tg_connect.html", me=me, who=who, home=HOME[me["role"]]) if who else go(HOME[me["role"]])


@web.post("/tg/connect", dependencies=[Depends(bot_on)])
def tg_connect(request: Request, con: Db, me: Account):
    who = ticket_of(request)
    if who:
        telegram.link(con, who["id"], me["user_id"])
        security.set_session_chat(con, request.cookies.get(COOKIE), who["id"])
        telegram.hello(con, who["id"], me["user_name"], me["role"])
    response = go(inside(who["to"], me["role"]) if who else HOME[me["role"]])
    response.delete_cookie(TICKET, path=config.BASE_PATH or "/")
    return response


# --- кабинет ---

@web.get("/app/start")
def start_points(request: Request, con: Db, company: Company, error: Said, name: str = ""):
    """Подключение новой сети: сначала пекарни, потом первая проверка."""
    return page(request, "start.html", company=company, points=service.point_list(con, company["id"]), error=error, typed=name[:80])


@web.post("/app/start/done")
def start_done(con: Db, company: Company, name: Annotated[str, Form()] = "", password: Annotated[str, Form()] = "",
               tz: Annotated[str, Form()] = ""):
    if name.strip() or password:  # пекарню вписали и сразу нажали «Готово»: она не должна пропасть
        try:
            service.add_point(con, company["id"], name, service.new_password(password), tz)
        except service.ServiceError as error:
            return refuse(con, f"/app/start?name={quote(name.strip()[:80])}", error)
    db.lock(con)
    if not con.execute("SELECT 1 FROM templates WHERE company_id=?", (company["id"],)).fetchone():
        service.create_template(con, company["id"], bakery.CHECKLIST_NAME, bakery.CHECKLIST)
        return go("/app/checklist/about")
    return go("/app")


@web.get("/app")
def dashboard(request: Request, con: Db, company: Company, error: Said, name: str = ""):
    templates = con.execute("SELECT * FROM templates WHERE company_id=? AND status='ready' ORDER BY id",
                            (company["id"],)).fetchall()
    points, work = service.summary(con, company["id"]), service.in_work(con, company["id"])
    if not points:
        return go("/app/start")
    questions = con.execute("SELECT COUNT(*) FROM template_items WHERE template_id=?", (templates[0]["id"],)).fetchone()[0] if templates else 0
    return page(request, "dashboard.html", company=company, questions=questions, draft=checklist.find(con, company["id"], "draft"), points=points, following=service.oldest(points),
                order=sorted(points, key=lambda p: p["audited"] or ""),
                unsent=[a for a in work if not a["sent_at"]], review=[a for a in work if a["review"]],
                templates=templates, unfinished=service.unfinished(con, company["id"]), error=error, typed=name[:80],
                bot=telegram.offer(con, company["user_id"]))


def email_of(con: sqlite3.Connection, user_id: int) -> str:
    return con.execute("SELECT email FROM users WHERE id=?", (user_id,)).fetchone()["email"]


@web.get("/app/me")
def me_page(request: Request, con: Db, company: Company, error: Said, done: bool = False):
    return page(request, "me.html", email=email_of(con, company["user_id"]), shared=company["is_demo"], error=error, done=done)


@web.post("/app/me/password")
def my_password(request: Request, con: Db, company: Company, current: Annotated[str, Form()], password: Annotated[str, Form()]):
    email, place = email_of(con, company["user_id"]), guard.visitor(request)
    if not guard.login_allowed(email, place):  # подбирать пароль здесь не легче, чем на входе
        return go("/app/me", guard.WAIT)
    chat_id = security.session_chat(con, request.cookies.get(COOKIE))
    try:
        service.set_own_password(con, company["user_id"], current, password)
    except service.ServiceError as error:
        if not isinstance(error, service.WrongPassword):  # старый пароль верный, это свой человек
            guard.login_done(email, place)
        return refuse(con, "/app/me", error)
    guard.login_done(email, place)
    if chat_id:  # пароль сменили прямо в Telegram, этот оставляем
        telegram.link(con, chat_id, company["user_id"])
    return signed_in(con, company["user_id"], company["role"], "/app/me?done=1", chat_id)


@web.post("/app/points")
def add_point(con: Db, company: Company, name: Annotated[str, Form()], password: Annotated[str, Form()],
              start: Annotated[bool, Form()] = False, tz: Annotated[str, Form()] = ""):
    try:
        point_id = service.add_point(con, company["id"], name, service.new_password(password), tz)
    except service.ServiceError as error:
        return refuse(con, ("/app/start" if start else "/app") + f"?name={quote(name.strip()[:80])}", error)
    return go("/app/start" if start else f"/app/points/{point_id}")


@web.post("/app/points/{point_id}/name")
def point_name(con: Db, company: Company, point_id: int, name: Annotated[str, Form()] = ""):
    try:
        service.rename_point(con, own(con, "point_list", point_id, company["id"]), name)
    except service.ServiceError as error:
        return refuse(con, f"/app/points/{point_id}", error)
    return go(f"/app/points/{point_id}")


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


# --- чек-лист ---

LIST = "/app/checklist"


def change_list(con: sqlite3.Connection, action, *args, back: str = LIST, done: str = LIST) -> RedirectResponse:
    try:
        action(con, *args)
    except service.ServiceError as error:
        return refuse(con, back, error)
    return go(done)


def own_question(con: sqlite3.Connection, item_id: int, company_id: int) -> sqlite3.Row:
    item = checklist.item_of(con, company_id, item_id)
    if not item:
        raise HTTPException(404)
    return item


@web.get(LIST)
def checklist_page(request: Request, con: Db, company: Company, error: Said):
    return page(request, "checklist.html", company=company, error=error, ai=drafter.enabled(), **checklist.overview(con, company["id"]))


@web.get(LIST + "/about")
def about_page(request: Request, con: Db, company: Company, error: Said):
    if not drafter.enabled():  # читать рассказ некому, отметить самому можно в чек-листе
        return go(LIST, error)
    return show_about(request, con, company, error)


def show_about(request: Request, con: sqlite3.Connection, company: sqlite3.Row, error: str, typed: str | None = None, status: int = 200) -> HTMLResponse:
    template = checklist.find(con, company["id"], "draft") or checklist.find(con, company["id"], "ready")
    first = not con.execute("SELECT 1 FROM audits WHERE company_id=?", (company["id"],)).fetchone() and not (template and template["about"])
    about = typed if typed is not None else template["about"] if template else ""
    return page(request, "about.html", status, company=company, about=about, first=first, limit=drafter.MAX_ABOUT, error=error)


@web.post(LIST + "/about")
def tell_about(request: Request, con: Db, company: Company, about: Annotated[str, Form()] = ""):
    try:
        trouble = checklist.describe(con, company["id"], about)
    except service.ServiceError as error:  # набранное возвращаем на место
        con.rollback()
        return show_about(request, con, company, str(error), about, 400)
    return go(LIST, trouble)


@web.post(LIST + "/features/{key}")
def set_feature(con: Db, company: Company, key: str, has: Annotated[bool, Form()]):
    return change_list(con, checklist.set_feature, company["id"], key, has, done=LIST + "#have")


@web.post(LIST + "/restore/{key}")
def restore_question(con: Db, company: Company, key: str):
    return change_list(con, checklist.restore, company["id"], key)


@web.get(LIST + "/items/new")
def new_question(request: Request, company: Company, error: Said, text: str = ""):
    return page(request, "item.html", company=company, item=None, base=None, text=text[:140], sections=catalog.SECTIONS, ai=drafter.enabled(), error=error)


@web.get(LIST + "/items/{item_id}")
def question_page(request: Request, con: Db, company: Company, item_id: int, error: Said):
    item = own_question(con, item_id, company["id"])
    return page(request, "item.html", company=company, item=item, base=checklist.origin(item), text=item["question"],
                sections=catalog.SECTIONS, ai=drafter.enabled(), error=error)


class Question:
    """Поля одного вопроса из формы. Если что-то не заполнено, словами отвечает checklist.save_item."""
    def __init__(self, question: Annotated[str, Form()] = "", section: Annotated[str, Form()] = "", points: Annotated[int, Form()] = 0,
                 need_photo: Annotated[bool, Form()] = False, expiry: Annotated[bool, Form()] = False, said: Annotated[str, Form()] = ""):
        self.all = (question, section, points, need_photo, expiry, said)


@web.post(LIST + "/items/new")
def add_question(con: Db, company: Company, form: Annotated[Question, Depends()]):
    return change_list(con, checklist.save_item, company["id"], None, *form.all, back=f"{LIST}/items/new?text={quote(form.all[0][:140])}")


@web.post(LIST + "/items/{item_id}")
def save_question(con: Db, company: Company, item_id: int, form: Annotated[Question, Depends()]):
    item = own_question(con, item_id, company["id"])
    return change_list(con, checklist.save_item, company["id"], item, *form.all, back=f"{LIST}/items/{item_id}")


@web.post(LIST + "/items/{item_id}/delete")
def delete_question(con: Db, company: Company, item_id: int):
    return change_list(con, checklist.delete_item, company["id"], own_question(con, item_id, company["id"]), back=f"{LIST}/items/{item_id}")


@web.post(LIST + "/save")
def save_list(con: Db, company: Company):
    return change_list(con, checklist.publish, company["id"], done="/app")


@web.post(LIST + "/discard")
def discard_list(con: Db, company: Company):
    return change_list(con, checklist.discard, company["id"])


@web.post(LIST + "/reset")
def reset_list(con: Db, company: Company):
    return change_list(con, checklist.reset, company["id"])


@web.get("/app/points/{point_id}")
def point_page(request: Request, con: Db, company: Company, point_id: int, error: Said):
    point = own(con, "point_list", point_id, company["id"])
    audits = con.execute("SELECT * FROM audits WHERE point_id=? AND finished_at IS NOT NULL ORDER BY finished_at DESC, id DESC",
                         (point_id,)).fetchall()
    tasks = con.execute("SELECT * FROM task_list WHERE point_id=? ORDER BY status DESC, due_at", (point_id,)).fetchall()
    templates = con.execute("SELECT * FROM templates WHERE company_id=? AND status='ready'", (company["id"],)).fetchall()
    fixed = {a["id"]: service.with_fixes(con, a["id"], accepted_only=True).score for a in audits}
    return page(request, "point.html", company=company, point=point, audits=audits, fixed=fixed, seen={a["id"]: service.seen(con, a["id"]) for a in audits}, templates=templates, error=error, unfinished=service.unfinished(con, company["id"], point_id),
                tasks=[with_overdue(t, point["tz"]) for t in tasks])


def with_overdue(task: sqlite3.Row, tz: str) -> dict:
    late = task_rules.overdue(task["status"], datetime.fromisoformat(task["due_at"]), service.local_now(tz))
    return {**dict(task), "overdue": late}


# --- проверка ---

@web.post("/app/audits")
def start(con: Db, company: Company, point_id: Annotated[int, Form()], template_id: Annotated[int, Form()]):
    db.lock(con)
    own(con, "points", point_id, company["id"])
    if begun := service.unfinished(con, company["id"], point_id):  # вторую пустую не заводим: ответы лежат в начатой
        return go(f"/app/audits/{begun['id']}/{begun['pos'] or 'finish'}")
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


@web.post("/app/audits/{audit_id}/delete")
def delete_audit(con: Db, company: Company, audit_id: int):
    try:
        files = service.drop_audit(con, own(con, "audits", audit_id, company["id"]))
    except service.ServiceError as error:
        return refuse(con, f"/app/audits/{audit_id}/result", error)
    con.commit()
    for name in files:
        (config.DATA_DIR / "photos" / name).unlink(missing_ok=True)
    return go("/app")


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
                now_score=service.with_fixes(con, audit_id, accepted_only=True).score,
                seen=service.seen(con, audit_id))


@web.post("/app/audits/{audit_id}/send")
def send(con: Db, company: Company, audit_id: int):
    try:
        audit = own(con, "audits", audit_id, company["id"])
        service.send(con, audit)
        telegram.sent(con, audit)
    except service.ServiceError as error:
        return refuse(con, f"/app/audits/{audit_id}/result", error)
    return go(f"/app/audits/{audit_id}/result")


@web.post("/app/audits/{audit_id}/link")
def change_link(con: Db, company: Company, audit_id: int):
    """Отчёт ушёл не тому: старая ссылка и старые адреса фото перестают открываться."""
    own(con, "audits", audit_id, company["id"])
    link = service.token()
    con.execute("UPDATE audits SET report_token=? WHERE id=?", (link, audit_id))
    files = photos.rename(con, audit_id)
    con.commit()
    for name in files:
        (config.DATA_DIR / "photos" / name).unlink(missing_ok=True)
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
    if item["kind"] == "expiry":
        dated = {r["photo_id"] for r in reads}
        pics.sort(key=lambda p: p["id"] not in dated)  # фото без даты показываем, пока дату не ввели
    pending = pics[-1] if pics and pics[-1]["id"] not in {r["photo_id"] for r in reads} else None
    tried = con.execute("SELECT * FROM ai_reads WHERE photo_id=?", (pics[-1]["id"],)).fetchone() if pics else None
    now = service.local_now(point["tz"])
    due = datetime.fromisoformat(item["due_at"]) if item["due_at"] else service.default_due(con, item, now)
    evening = datetime.combine(now.date(), time(20))
    quick = [(name, evening + timedelta(days=days)) for name, days in (("Сегодня", 0), ("Завтра", 1), ("3 дня", 3))]
    following = con.execute("SELECT * FROM audit_items WHERE audit_id=? AND pos=?", (audit_id, pos + 1)).fetchone()
    return page(request, "question.html", company=company, audit=audit, item=item, point=point, total=total,
                photos=pics, reads=reads, bad=[r for r in reads if r["state"] in BAD], task_title=service.task_title(con, item),
                following=following, error=error,
                pending=pending, tried=tried, scan=bool(item["kind"] == "expiry" and pending and not tried and reader.enabled()),
                due=due, now=now, last=now + timedelta(days=config.DUE_DAYS), quick=[(name, at) for name, at in quick if at > now])


@web.post("/app/audits/{audit_id}/{pos}")
def answer(con: Db, company: Company, audit_id: int, pos: int, answer: Annotated[str, Form()],
           comment: Annotated[str, Form()] = "", photo: Annotated[UploadFile | None, File()] = None,
           due_at: Annotated[str, Form()] = "", seen: Annotated[int | None, Form()] = None):
    audit, item = own_item(con, audit_id, pos, company["id"])
    point = own(con, "point_list", audit["point_id"], company["id"])
    saved, trouble = None, []
    try:
        if (data := read_upload(photo)) and not audit["finished_at"]:  # фото первым: пока его сжимаем, база свободна
            try:
                saved = photos.save(con, company["id"], data, audit_item_id=item["id"])
            except photos.PhotoError as error:
                trouble.append(str(error))  # фото не подошло, но ответ и комментарий человек уже набрал
        service.set_answer(con, item, answer, comment, seen)
        if answer == scoring.NO:
            try:
                service.set_task(con, item, due_at, service.local_now(point["tz"]))
            except service.BadDue as error:  # пока писал и снимал, выбранный срок мог пройти
                trouble.append(str(error))
    except service.ServiceError as error:
        if saved:
            photos.drop(con, saved)
        return refuse(con, f"/app/audits/{audit_id}/{pos}", error)
    if trouble:
        return go(f"/app/audits/{audit_id}/{pos}", ". ".join(trouble + ["Отметка и комментарий сохранены"] * (answer == scoring.NO)))
    # всё отвечено, значит человек вернулся поправить один пункт: остальные второй раз не показываем
    more = con.execute("SELECT 1 FROM audit_items WHERE audit_id=? AND answer IS NULL", (audit_id,)).fetchone()
    last = con.execute("SELECT MAX(pos) FROM audit_items WHERE audit_id=?", (audit_id,)).fetchone()[0]
    return go(f"/app/audits/{audit_id}/{pos + 1}" if more and pos < last else f"/app/audits/{audit_id}/finish")


@web.post("/app/audits/{audit_id}/{pos}/photo")
def add_photo(con: Db, company: Company, audit_id: int, pos: int, photo: Annotated[UploadFile | None, File()] = None):
    audit, item = own_item(con, audit_id, pos, company["id"])
    here = f"/app/audits/{audit_id}/{pos}"
    if audit["finished_at"]:
        return go(here, "Проверка уже завершена, это фото в неё не попало")
    try:
        photos.save(con, company["id"], read_upload(photo), audit_item_id=item["id"])
    except photos.PhotoError as error:
        return refuse(con, here, error)
    return go(here)


@web.post("/app/audits/{audit_id}/{pos}/photo/{photo_id}/delete")
def delete_photo(con: Db, company: Company, audit_id: int, pos: int, photo_id: int):
    db.lock(con)  # «Завершить» в ту же секунду увидит либо фото, либо что его уже нет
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
    photo = con.execute("SELECT * FROM photos WHERE audit_item_id=? AND id NOT IN (SELECT photo_id FROM expiry_reads WHERE photo_id IS NOT NULL) ORDER BY id DESC LIMIT 1", (item["id"],)).fetchone()
    if photo and item["kind"] == "expiry" and reader.enabled():
        try:
            service.read_photo(con, company["id"], item, photo, own(con, "points", audit["point_id"], company["id"])["tz"])
        except service.ServiceError as error:
            return refuse(con, here, error)
    return go(here)


@web.post("/app/audits/{audit_id}/{pos}/expiry")
def add_expiry(con: Db, company: Company, audit_id: int, pos: int, product: Annotated[str, Form()] = "",
               use_by: Annotated[str, Form()] = "", use_by_time: Annotated[str, Form()] = "", photo: Annotated[int, Form()] = 0,
               undated: Annotated[bool, Form()] = False):
    audit, item = own_item(con, audit_id, pos, company["id"])
    point = own(con, "point_list", audit["point_id"], company["id"])
    here = f"/app/audits/{audit_id}/{pos}"
    # дату вводят к тому фото, которое человек видел: второй телефон мог уже прислать следующее
    last = con.execute("SELECT MAX(id) FROM photos WHERE audit_item_id=? AND (?=0 OR id=?)", (item["id"], photo, photo)).fetchone()[0]
    try:
        if undated:
            service.add_undated(con, item, product, last)
        else:
            service.add_expiry(con, item, point["tz"], product, Label(use_by=use_by or None, use_by_time=use_by_time or None), "person", last)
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
    fixed = {p["task_id"]: p for p in con.execute("SELECT p.* FROM photos p JOIN tasks t ON t.id=p.task_id JOIN audit_items i ON i.id=t.audit_item_id "
                                                  "WHERE i.audit_id=? AND t.status='closed' ORDER BY p.id", (audit["id"],))}
    return page(request, "report.html", fixed=fixed, mine=mine, audit=audit, point=point, items=rows, photos=pics, reads=reads, tasks=tasks,
                now=service.with_fixes(con, audit["id"], accepted_only=True), seen=service.seen(con, audit["id"]))


def task_photos(con: sqlite3.Connection, task: sqlite3.Row) -> dict:
    return {"before": service.photos_before(con, task),
            "after": con.execute("SELECT * FROM photos WHERE task_id=? ORDER BY id", (task["id"],)).fetchall()}


@web.get("/app/tasks/{task_id}")
def task_for_checker(request: Request, con: Db, company: Company, task_id: int, error: Said):
    """Проверяющий следит за задачей, принимает фото или возвращает. Исправляет её только пекарня."""
    task = own(con, "task_list", task_id, company["id"])
    point = own(con, "point_list", task["point_id"], company["id"])
    left = con.execute("SELECT COUNT(*) FROM task_list WHERE audit_id=? AND status='review'", (task["audit_id"],)).fetchone()[0]
    return page(request, "task.html", company=company, task=with_overdue(task, point["tz"]), point=point, error=error,
                left=left, again=service.new_due(con, task, service.local_now(point["tz"])).isoformat(), **task_photos(con, task))


@web.post("/app/tasks/{task_id}/accept")
def accept_task(con: Db, company: Company, task_id: int, photo: Annotated[int, Form()] = 0):
    db.lock(con)
    task = own(con, "task_list", task_id, company["id"])
    try:
        if photo and task["status"] == task_rules.REVIEW and photo != task_photos(con, task)["after"][-1]["id"]:
            raise task_rules.TaskError("Пекарня прислала ещё одно фото, посмотрите его")
        service.accept_task(con, task)
        telegram.accepted(con, task)
    except task_rules.TaskError as error:
        return refuse(con, f"/app/tasks/{task_id}", error)
    return go(f"/app/audits/{task['audit_id']}/review")


@web.post("/app/tasks/{task_id}/reopen")
def reopen_task(con: Db, company: Company, task_id: int, comment: Annotated[str, Form()] = ""):
    task = own(con, "task_list", task_id, company["id"])
    point = own(con, "point_list", task["point_id"], company["id"])
    try:
        service.reopen_task(con, task, comment, service.local_now(point["tz"]))
        telegram.returned(con, task_id)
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
def staff_home(request: Request, con: Db, me: Staff, error: Said):
    return page(request, "staff_home.html", me=me, error=error, audits=service.in_work(con, me["id"], me["user_id"]),
                bot="" if telegram.owner(con, security.session_chat(con, request.cookies.get(COOKIE))) else telegram.bot_link())


@web.get("/my/audits/{audit_id}")
def staff_audit(request: Request, con: Db, me: Staff, audit_id: int, error: Said):
    rows = con.execute("SELECT * FROM task_list WHERE audit_id=? AND account_id=? AND sent_at IS NOT NULL ORDER BY due_at, id",
                       (audit_id, me["user_id"])).fetchall()
    if not rows:
        raise HTTPException(404)
    audit = own(con, "audits", audit_id, me["id"])
    point = own(con, "point_list", audit["point_id"], me["id"])
    tasks = [with_overdue(t, point["tz"]) for t in rows]
    return page(request, "staff.html", me=me, error=error, audit=audit, point=point, tasks=tasks,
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
    if task["status"] == task_rules.CLOSED:
        return go(f"/my/audits/{task['audit_id']}", "Проверяющий уже принял это исправление")
    if len(task_photos(con, task)["after"]) - task["photos_before_return"] >= config.FIXES_PER_TASK:
        return go(f"/my/audits/{task['audit_id']}", "Фото уже у проверяющего, больше не нужно")
    try:
        saved = photos.save(con, me["id"], read_upload(photo), task_id=task_id)
        task = my_task(con, me, task_id)  # пока фото сжималось, проверяющий мог ответить
        if task["status"] != task_rules.REVIEW:  # со второго телефона прислали ещё одно: проверяющий увидит оба
            try:
                service.submit_task(con, task)
                telegram.photo(con, task)
            except task_rules.TaskError:
                photos.drop(con, saved)
                raise
    except (photos.PhotoError, task_rules.TaskError) as error:
        return refuse(con, f"/my/tasks/{task_id}", error)
    following = con.execute("SELECT id FROM task_list WHERE audit_id=? AND account_id=? AND status='open' ORDER BY due_at, id LIMIT 1",
                            (task["audit_id"], me["user_id"])).fetchone()
    return go(f"/my/tasks/{following['id']}" if following else f"/my/audits/{task['audit_id']}")


@web.get("/photo/{filename}")
def photo_file(con: Db, filename: str):
    """Имя файла случайное, 32 знака: открыть фото может только тот, кому его показали в отчёте или задаче."""
    file = config.DATA_DIR / "photos" / by_token(con, "photos", "filename", filename)["filename"]
    if not file.is_file():
        raise HTTPException(404)
    return FileResponse(file, media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=86400"})


# --- ошибки ---

@app.exception_handler(GoTo)
def go_to(request: Request, place: GoTo):
    if request.method != "POST":
        return go(str(place))
    response = go(str(place), place.lost)
    if str(place) == "/login" and (back := came_from(request)):
        response.set_cookie(BACK, back.removeprefix(config.BASE_PATH), max_age=600, httponly=True, samesite="lax",
                            secure=config.COOKIE_SECURE, path=config.BASE_PATH or "/")
    return response


def came_from(request: Request) -> str:
    """Страница, где нажали кнопку. Только своя: чужой адрес в ссылку не попадёт."""
    back = urlsplit(request.headers.get("referer", ""))
    return back.path if back.netloc == request.headers.get("host") and back.path.startswith((config.BASE_PATH or "") + "/") and not back.path.startswith("//") else ""


def sorry(request: Request, code: int, text: str = "") -> HTMLResponse:
    home = "/login" if COOKIE in request.cookies else "/"  # кто вошёл, попадёт оттуда к себе, а не на рекламу
    if code == 404:
        return page(request, "message.html", 404, home=home, title="Такой страницы нет", text="Проверьте ссылку или вернитесь на главную.")
    return page(request, "message.html", code, home=home, back=came_from(request), title="Не получилось", text=text or "Вернитесь на главную и попробуйте снова.")


@app.exception_handler(AnyHttpError)
def http_error(request: Request, error: AnyHttpError):
    return sorry(request, error.status_code)


@app.exception_handler(RequestValidationError)
def bad_request(request: Request, _: Exception):
    return sorry(request, 404 if request.method == "GET" else 400)


@app.exception_handler(OverflowError)
def huge_number(request: Request, _: Exception):
    return sorry(request, 404)  # номер длиннее, чем бывает в базе


@app.exception_handler(sqlite3.OperationalError)
def crowded(request: Request, error: sqlite3.OperationalError):
    if "locked" not in str(error):
        raise error
    return sorry(request, 503, "Сейчас много людей сразу. Подождите минуту и попробуйте снова.")


@app.exception_handler(Exception)
def broken(request: Request, _: Exception):
    return locked(request, sorry(request, 500, "Попробуйте ещё раз чуть позже."))  # эта страница идёт мимо safe_headers


async def swallow(request: Request) -> None:
    """Дочитываем, не сохраняя. Если ответить на полпути, соединение может порваться раньше, чем дойдёт причина отказа."""
    if int(request.headers["content-length"]) <= 10 * guard.UPLOAD_BYTES:
        try:
            async for _ in request.stream():
                pass
        except ClientDisconnect:
            pass


async def seat(place: str) -> bool:
    """Пока ждём места, тело не читаем: файл стоит у отправителя и памяти не занимает."""
    until = time_now() + guard.PATIENCE
    while not guard.UPLOADS.enter(place):
        if time_now() >= until:
            return False
        await asyncio.sleep(.3)
    return True


@app.middleware("http")
async def safe_headers(request: Request, call_next):
    if refused := guard.refusal(request):
        if refused[0] == 413:
            await swallow(request)
        return locked(request, sorry(request, *refused))
    if not guard.heavy(request):
        return locked(request, to_script(request, await call_next(request)))
    place = guard.visitor(request)
    if not await seat(place):
        await swallow(request)
        return locked(request, sorry(request, 503, guard.CROWD))
    try:
        response = await call_next(request)
        if "lost" in request.scope:  # фото осталось на странице, получив 503, она отправит его ещё раз
            response = sorry(request, 503, guard.LOST)
        return locked(request, to_script(request, response))
    finally:
        guard.UPLOADS.leave(place)


app.add_middleware(guard.Hurry)


def to_script(request: Request, response: Response) -> Response:
    """Форму с фото отправляет скрипт, чтобы при обрыве связи снимок остался в форме. Адрес следующей страницы отдаём ему, перейдёт он сам."""
    if response.status_code == 303 and "x-script" in request.headers:
        response.status_code = 200
        response.headers["X-To"] = response.headers["location"]
        del response.headers["location"]
    return response


def locked(request: Request, response: Response) -> Response:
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
    @app.get(config.BASE_PATH)
    def with_slash(request: Request):
        return RedirectResponse(url("/") + (f"?{request.url.query}" if request.url.query else ""))
app.mount(config.BASE_PATH + "/static", StaticFiles(directory=HERE / "static"), name="static")
