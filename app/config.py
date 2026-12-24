import os
from pathlib import Path

APP_NAME = "Без крошек"
BASE_PATH = os.getenv("BASE_PATH", "").rstrip("/")
DATA_DIR = Path(os.getenv("DATA_DIR", "data"))
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "0") == "1"
READY_PASSWORD = os.getenv("READY_PASSWORD", "")  # пароль двух учёток заполненной сети, пусто = сеть не создаётся
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
AI_MODEL = os.getenv("AI_MODEL", "claude-sonnet-5-6")
AI_DAILY_LIMIT = int(os.getenv("AI_DAILY_LIMIT", "300"))  # чтений в сутки на весь сервис
AI_COMPANY_LIMIT = int(os.getenv("AI_COMPANY_LIMIT", "40"))  # и на одну сеть
AI_NEW_LIMIT = 100  # и на все сети моложе суток вместе: иначе один человек заведёт десять сетей и заберёт всё
LEADS_OWNER = os.getenv("LEADS_OWNER", "").strip()  # кто собирает заявки: имя и контакт. Пусто = формы заявки нет
TG_BOT_TOKEN = os.getenv("TG_BOT_TOKEN", "")  # заявки приходят сюда, пусто = только в базу
TG_CHAT_ID = os.getenv("TG_CHAT_ID", "")
TG_BOT_NAME = os.getenv("TG_BOT_NAME", "").strip().lstrip("@")  # адрес бота для кнопки «Написать в Telegram», пусто = кнопки нет
TG_API = os.getenv("TG_API", "https://api.telegram.org")  # другой адрес нужен только для проверки на поддельном Telegram
PUBLIC_URL = os.getenv("PUBLIC_URL", "").rstrip("/")  # полный адрес сервиса с https. Пусто = бот задачи не присылает
NUMBERS_PASSWORD = os.getenv("NUMBERS_PASSWORD", "")  # вход на страницу с цифрами, пусто = страницы нет
PROXY_HOPS = int(os.getenv("PROXY_HOPS", "0"))  # сколько своих прокси стоит перед сервисом
POINTS_LIMIT = int(os.getenv("POINTS_LIMIT", "60"))  # пекарен в одной сети
AUDITS_PER_DAY = 100  # новых проверок на сеть
PHOTOS_PER_ITEM = 10
PHOTOS_PER_DAY = 500  # на одну сеть
PHOTOS_NEW = 100  # на сеть моложе суток
PHOTOS_NEW_TOTAL = 300  # и на все сети моложе суток вместе, как у ИИ: иначе десяток пустых сетей заберёт всё
PHOTOS_TOTAL = 1500  # на весь сервис
DATES_PER_ITEM = 50
FIXES_PER_TASK = 5  # фото исправления за один раз, проверяющий видит все
DUE_DAYS = 90  # дальше срок задачи не ставим: скорее всего, промахнулись годом
FREE_BYTES = 1024 * 1024 * 1024  # меньше на диске не оставляем, иначе встанет база
MAX_PHOTO_BYTES = 10 * 1024 * 1024
