import os
from pathlib import Path

APP_NAME = "Без крошек"
BASE_PATH = os.getenv("BASE_PATH", "").rstrip("/")
DATA_DIR = Path(os.getenv("DATA_DIR", "data"))
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "0") == "1"
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
READY_PASSWORD = os.getenv("READY_PASSWORD", "")  # пароль двух учёток заполненной сети, пусто = сеть не создаётся
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
AI_MODEL = os.getenv("AI_MODEL", "claude-sonnet-5-6")
AI_DAILY_LIMIT = int(os.getenv("AI_DAILY_LIMIT", "300"))  # чтений в сутки на весь сервис
AI_COMPANY_LIMIT = int(os.getenv("AI_COMPANY_LIMIT", "40"))  # и на одну сеть
PROXY_HOPS = int(os.getenv("PROXY_HOPS", "0"))  # сколько своих прокси стоит перед сервисом
POINTS_LIMIT = int(os.getenv("POINTS_LIMIT", "60"))  # пекарен в одной сети
AUDITS_PER_DAY = 100  # новых проверок на сеть
PHOTOS_PER_ITEM = 10
PHOTOS_PER_DAY = 500  # на одну сеть
FREE_BYTES = 500 * 1024 * 1024  # меньше на диске не оставляем, иначе встанет база
MAX_PHOTO_BYTES = 10 * 1024 * 1024
