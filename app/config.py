import os
from pathlib import Path

APP_NAME = "Корка"
BASE_PATH = os.getenv("BASE_PATH", "").rstrip("/")
DATA_DIR = Path(os.getenv("DATA_DIR", "data"))
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "0") == "1"
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
MAX_PHOTO_BYTES = 10 * 1024 * 1024
