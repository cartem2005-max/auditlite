"""Защита от перебора и мусора: сколько раз, с какого адреса, какого веса и откуда пришёл запрос.

Счётчики лежат в памяти: сервис работает одним процессом, адреса людей в базу не попадают.
"""
import asyncio
import threading
import time
from collections import deque
from ipaddress import ip_address, ip_network
from urllib.parse import urlsplit

from fastapi import Request

from . import config

FORM_BYTES = 64 * 1024  # вход, регистрация, заявка
UPLOAD_BYTES = config.MAX_PHOTO_BYTES + 2 * 1024 * 1024  # запас, чтобы на фото чуть больше 10 МБ ответить словами
CROWD = "Сейчас отправляют слишком много фото, попробуйте ещё раз через минуту"
WAIT = "Слишком много попыток. Подождите 15 минут и попробуйте снова"
LOST = "Связь пропала на полпути, попробуйте ещё раз"
WAIT_HOUR = "Слишком много попыток. Попробуйте через час"


class Limit:
    def __init__(self, times: int, seconds: int):
        self.times, self.seconds = times, seconds
        self.seen: dict[str, deque] = {}
        self.lock = threading.Lock()

    def hit(self, key: str) -> bool:
        """Попытка записывается до проверки пароля, иначе сотня одновременных запросов проскочит."""
        now = time.monotonic()
        with self.lock:
            if len(self.seen) > 10_000:
                self.seen = {k: q for k, q in self.seen.items() if q and q[-1] > now - self.seconds}
            mine = self.seen.setdefault(key, deque())
            while mine and mine[0] <= now - self.seconds:
                mine.popleft()
            if len(mine) >= self.times:
                return False
            mine.append(now)
            return True

    def has(self, key: str) -> bool:
        with self.lock:
            return bool(self.seen.get(key)) and self.seen[key][-1] > time.monotonic() - self.seconds

    def forget(self, key: str) -> None:
        with self.lock:
            self.seen.pop(key, None)

    def undo(self, key: str) -> None:
        with self.lock:
            if self.seen.get(key):
                self.seen[key].pop()


class Crowd:
    """Сколько больших запросов принимаем одновременно. Каждое фото в пути занимает память, сотня разом роняет сервис."""

    def __init__(self, total: int, each: int):
        self.total, self.each = total, each
        self.now: dict[str, int] = {}
        self.lock = threading.Lock()

    def enter(self, place: str) -> bool:
        with self.lock:
            if sum(self.now.values()) >= self.total or self.now.get(place, 0) >= self.each:
                return False
            self.now[place] = self.now.get(place, 0) + 1
            return True

    def leave(self, place: str) -> None:
        with self.lock:
            self.now[place] -= 1
            if not self.now[place]:
                del self.now[place]


UPLOADS = Crowd(16, 6)  # всего и с одного адреса
PATIENCE = 15  # секунд ждём свободного места, прежде чем отказать
SILENCE, SENDING = 20, 120  # секунд ждём следующий кусок и всю отправку целиком, дольше и страница не ждёт
LOGIN_HERE = Limit(8, 900)  # один логин с одного адреса
LOGIN_PLACE = Limit(40, 900)  # один адрес, любые логины
LOGIN_EVERYWHERE = Limit(300, 3600)  # один логин со всех адресов сразу
LOGIN_KNOWN = Limit(1, 30 * 86400)  # отсюда этот человек уже входил
SIGNUP_TRY = Limit(40, 3600)
SIGNUP = Limit(10, 3600)  # новых сетей с одного адреса
LEAD = Limit(10, 3600)  # заявок с одного адреса
STEP = Limit(1, 86400)  # один шаг воронки с одного адреса
STEP_ANY = Limit(60, 3600)
NUMBERS = Limit(10, 900)  # неверных паролей к странице с цифрами
ALL = (LOGIN_HERE, LOGIN_PLACE, LOGIN_EVERYWHERE, LOGIN_KNOWN, SIGNUP_TRY, SIGNUP, LEAD, STEP, STEP_ANY, NUMBERS)


def visitor(request: Request) -> str:
    """Адрес посетителя. X-Forwarded-For может прислать кто угодно, верим только хвосту, который добавил наш прокси."""
    chain = [part.strip() for part in ",".join(request.headers.getlist("x-forwarded-for")).split(",") if part.strip()]
    hops = config.PROXY_HOPS
    address = chain[-hops] if 0 < hops <= len(chain) else request.client.host if request.client else ""
    try:
        if ip_address(address).version == 6:  # одному человеку дают целую подсеть
            return str(ip_network(f"{address}/64", strict=False))
    except ValueError:
        pass
    return address


def login_allowed(login: str, place: str, shared: bool = False) -> bool:
    """Кто-то чужой может нарочно исчерпать общий счётчик логина, поэтому знакомый адрес пускаем и тогда.
    Логин готовой сети известен всем, её общим счётчиком закрыл бы любой."""
    here = f"{login}|{place}"
    return LOGIN_PLACE.hit(place) and LOGIN_HERE.hit(here) and (shared or LOGIN_EVERYWHERE.hit(login) or LOGIN_KNOWN.has(here))


def login_done(login: str, place: str) -> None:
    """Пароль верный: прошлые промахи этого человека больше не считаются."""
    LOGIN_PLACE.undo(place)
    LOGIN_EVERYWHERE.undo(login)
    LOGIN_HERE.forget(f"{login}|{place}")
    LOGIN_KNOWN.forget(f"{login}|{place}")
    LOGIN_KNOWN.hit(f"{login}|{place}")


def refusal(request: Request) -> tuple[int, str] | None:
    """Проверка запроса до того, как его тело прочитано."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return None
    if not from_our_page(request):
        return 403, "Откройте сервис и нажмите кнопку там"
    size = request.headers.get("content-length", "")
    if not size.isdigit() or "transfer-encoding" in request.headers:  # с двумя сразу размер в заголовке ничего не значит
        return 411, "Обновите страницу и попробуйте снова"
    small = request.url.path.removeprefix(config.BASE_PATH) in ("/login", "/signup", "/request", "/step")
    photo = request.headers.get("content-type", "").startswith("multipart/form-data")  # остальное целиком ложится в память
    if int(size) > (UPLOAD_BYTES if photo and not small else FORM_BYTES):
        return 413, "Слишком большой файл. Фото до 10 МБ"
    return None


class Hurry:
    """Телефон начал слать фото и пропал со связи. Без этого срока он держал бы место, пока сервис не перезапустят."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        until = whole = None

        async def hurried():
            nonlocal until, whole
            if whole:  # тело уже пришло, дальше сервис просто слушает, не ушёл ли человек
                return await receive()
            until = until or time.monotonic() + SENDING
            try:
                message = await asyncio.wait_for(receive(), min(SILENCE, max(until - time.monotonic(), 0)))
            except TimeoutError:
                scope["lost"] = True
                return {"type": "http.disconnect"}
            whole = not message.get("more_body")
            return message

        await self.app(scope, hurried, send)


def heavy(request: Request) -> bool:
    size = request.headers.get("content-length", "")
    return request.method == "POST" and size.isdigit() and int(size) > FORM_BYTES


def from_our_page(request: Request) -> bool:
    """Чужой сайт не может нажать кнопку за вошедшего человека."""
    site = request.headers.get("sec-fetch-site")
    if site:
        return site in ("same-origin", "none")
    origin = request.headers.get("origin")
    return origin is None or urlsplit(origin).netloc == request.headers.get("host")
