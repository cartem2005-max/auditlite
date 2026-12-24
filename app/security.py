import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

from .db import insert

SESSION_DAYS = 14
WEAK = ("1234", "4321", "qwer", "йцук", "passw", "parol", "пароль", "abcd", "admin", "1111", "0000")


def weak_password(password: str) -> bool:
    """Такие подбирают первыми. То же правило сразу показывает полоска под полем (send.js)."""
    low = password.lower()
    return len(password) < 8 or len(set(low)) < 5 or password.isdigit() or any(w in low for w in WEAK)


def like_login(password: str, login: str) -> bool:
    """Vokzalnaya1 для пекарни vokzalnaya подберут первым."""
    if password.strip().lower() == login.lower():
        return True
    letters = [re.sub(r"[^a-zа-яё]", "", text.lower()) for text in (password, login.split("@")[0])]
    return bool(letters[0]) and letters[0] == letters[1]


_hands = threading.BoundedSemaphore(4)  # каждый пароль берёт 16 МБ памяти, поэтому больше четырёх сразу не считаем


def _scrypt(password: str, salt: bytes) -> str:
    with _hands:
        return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1).hex()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return salt.hex() + ":" + _scrypt(password, salt)


def check_password(password: str, stored: str) -> bool:
    salt, digest = stored.split(":")
    return hmac.compare_digest(_scrypt(password, bytes.fromhex(salt)), digest)


NOBODY = hash_password(secrets.token_hex(16))  # с ним сверяем пароль, когда логина нет: ответ идёт столько же времени


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def open_session(con: sqlite3.Connection, user_id: int, chat_id: int | None = None) -> str:
    """В базе лежит только отпечаток: утечка базы не даёт войти."""
    token = secrets.token_urlsafe(32)
    expires = (datetime.now(timezone.utc) + timedelta(days=SESSION_DAYS)).isoformat(timespec="seconds")
    con.execute("DELETE FROM sessions WHERE expires_at<?", (datetime.now(timezone.utc).isoformat(timespec="seconds"),))
    insert(con, "sessions", token_hash=_digest(token), user_id=user_id, expires_at=expires, chat_id=chat_id)
    return token


def session_chat(con: sqlite3.Connection, token: str | None) -> int | None:
    """Номер чата, если вошли из Telegram."""
    row = con.execute("SELECT chat_id FROM sessions WHERE token_hash=?", (_digest(token or ""),)).fetchone()
    return row["chat_id"] if row else None


def set_session_chat(con: sqlite3.Connection, token: str | None, chat_id: int) -> None:
    con.execute("UPDATE sessions SET chat_id=? WHERE token_hash=?", (chat_id, _digest(token or "")))


def session_account(con: sqlite3.Connection, token: str | None) -> sqlite3.Row | None:
    """Компания и человек, который вошёл: id и name от компании, user_* от человека."""
    if not token:
        return None
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return con.execute(
        "SELECT c.*, u.id AS user_id, u.name AS user_name, u.role FROM sessions s JOIN users u ON u.id=s.user_id "
        "JOIN companies c ON c.id=u.company_id WHERE s.token_hash=? AND s.expires_at>?", (_digest(token), now)).fetchone()


def close_session(con: sqlite3.Connection, token: str | None) -> None:
    if token:
        con.execute("DELETE FROM sessions WHERE token_hash=?", (_digest(token),))
