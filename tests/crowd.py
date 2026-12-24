"""Толпа с тяжёлыми фото. Запускается в CI против контейнера с 1 ГБ памяти: python tests/crowd.py АДРЕС ФОТО
Раньше полтора десятка таких снимков роняли сервис."""
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, Request, build_opener

HOME, PHOTO = sys.argv[1], Path(sys.argv[2]).read_bytes()
PEOPLE, EACH = 10, 6

browser = build_opener(HTTPCookieProcessor(CookieJar()))


def send(path: str, fields: dict) -> str:
    return browser.open(HOME + path, urlencode(fields).encode()).url


send("/signup", {"company": "Толпа", "name": "Анна", "email": "crowd@example.com", "password": "hleb-sol-77"})
send("/app/points", {"name": "Лесная", "password": "smena-hleb-3"})
send("/app/templates/bakery", {})
audit = send("/app/audits", {"point_id": 1, "template_id": 1}).rsplit("/", 1)[0]


def shoot(n: int) -> str:
    """Один телефон: занято, значит ждём и шлём снова, как это делает страница."""
    body = b'--x\r\nContent-Disposition: form-data; name="photo"; filename="a.jpg"\r\nContent-Type: image/jpeg\r\n\r\n' + PHOTO + b"\r\n--x--\r\n"
    for _ in range(40):
        try:
            browser.open(Request(f"{audit}/{n % 20 + 1}/photo", body, {
                "Content-Type": "multipart/form-data; boundary=x", "X-Forwarded-For": f"203.0.113.{n % PEOPLE}"}), timeout=120).read()
            return "принято"
        except HTTPError as error:
            if error.code != 503:
                return f"ошибка {error.code}"
            time.sleep(2)
        except OSError as error:
            return f"обрыв {type(error).__name__}"
    return "не дождались"


began = time.monotonic()
with ThreadPoolExecutor(PEOPLE * EACH) as phones:
    result = Counter(phones.map(shoot, range(PEOPLE * EACH)))
print(f"{len(PHOTO) / 1e6:.1f} МБ, {dict(result)}, {time.monotonic() - began:.0f} с")
sys.exit(set(result) != {"принято"})
