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
MAX_PHOTO_BYTES = 10 * 1024 * 1024
