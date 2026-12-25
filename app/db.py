"""SQLite без ORM: одна база в одном файле, соединение на каждый запрос."""
import sqlite3
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

from . import config
from .catalog import RENAMED

SCHEMA = """
CREATE TABLE IF NOT EXISTS companies(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, is_demo INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  name TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('checker','staff')),
  email TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions(
  token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  expires_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS points(
  id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  name TEXT NOT NULL, user_id INTEGER REFERENCES users(id) ON DELETE SET NULL, tz TEXT NOT NULL DEFAULT 'Europe/Moscow');
CREATE TABLE IF NOT EXISTS templates(
  id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  name TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'draft', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS template_items(
  id INTEGER PRIMARY KEY AUTOINCREMENT, template_id INTEGER NOT NULL REFERENCES templates(id) ON DELETE CASCADE,
  pos INTEGER NOT NULL, section TEXT NOT NULL, question TEXT NOT NULL, points INTEGER NOT NULL,
  need_photo INTEGER NOT NULL, critical INTEGER NOT NULL, kind TEXT NOT NULL DEFAULT 'plain', task_title TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audits(
  id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  point_id INTEGER NOT NULL REFERENCES points(id) ON DELETE CASCADE, template_name TEXT NOT NULL,
  started_at TEXT NOT NULL, finished_at TEXT, sent_at TEXT, score INTEGER, critical_failed INTEGER NOT NULL DEFAULT 0,
  report_token TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS audit_items(
  id INTEGER PRIMARY KEY, audit_id INTEGER NOT NULL REFERENCES audits(id) ON DELETE CASCADE,
  pos INTEGER NOT NULL, section TEXT NOT NULL, question TEXT NOT NULL, points INTEGER NOT NULL,
  need_photo INTEGER NOT NULL, critical INTEGER NOT NULL, kind TEXT NOT NULL, task_title TEXT NOT NULL,
  answer TEXT, comment TEXT NOT NULL DEFAULT '',
  due_at TEXT, UNIQUE(audit_id, pos));
CREATE TABLE IF NOT EXISTS tasks(
  id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  audit_item_id INTEGER NOT NULL UNIQUE REFERENCES audit_items(id) ON DELETE CASCADE,
  point_id INTEGER NOT NULL REFERENCES points(id) ON DELETE CASCADE, title TEXT NOT NULL,
  details TEXT NOT NULL DEFAULT '', due_at TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open', return_comment TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL, closed_at TEXT, photos_before_return INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS photos(
  id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  filename TEXT NOT NULL UNIQUE, audit_item_id INTEGER REFERENCES audit_items(id) ON DELETE CASCADE,
  task_id INTEGER REFERENCES tasks(id) ON DELETE CASCADE, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS expiry_reads(
  id INTEGER PRIMARY KEY AUTOINCREMENT, audit_item_id INTEGER NOT NULL REFERENCES audit_items(id) ON DELETE CASCADE,
  photo_id INTEGER REFERENCES photos(id) ON DELETE SET NULL, product TEXT NOT NULL,
  source TEXT NOT NULL, use_by TEXT NOT NULL, state TEXT NOT NULL, verdict TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ai_reads(
  id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  photo_id INTEGER NOT NULL UNIQUE REFERENCES photos(id) ON DELETE CASCADE, model TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'started', why TEXT NOT NULL DEFAULT '', raw_text TEXT NOT NULL DEFAULT '',
  product TEXT NOT NULL DEFAULT '', tokens_in INTEGER NOT NULL DEFAULT 0, tokens_out INTEGER NOT NULL DEFAULT 0,
  ms INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ai_spent(day TEXT NOT NULL, company_id INTEGER NOT NULL, reads INTEGER NOT NULL,
  PRIMARY KEY(day, company_id));
CREATE TABLE IF NOT EXISTS ai_drafts(
  id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  about TEXT NOT NULL, model TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'started', answer TEXT NOT NULL DEFAULT '{}',
  dropped INTEGER NOT NULL DEFAULT 0, tokens_in INTEGER NOT NULL DEFAULT 0, tokens_out INTEGER NOT NULL DEFAULT 0,
  ms INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  type TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(company_id, type));
CREATE TABLE IF NOT EXISTS steps(day TEXT NOT NULL, source TEXT NOT NULL, step TEXT NOT NULL, people INTEGER NOT NULL,
  PRIMARY KEY(day, source, step));
CREATE TABLE IF NOT EXISTS leads(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, contact TEXT NOT NULL, size TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, sent_at TEXT);
CREATE TABLE IF NOT EXISTS telegrams(
  chat_id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS notices(
  id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL REFERENCES telegrams(chat_id) ON DELETE CASCADE, key TEXT NOT NULL,
  text TEXT NOT NULL, path TEXT NOT NULL, created_at TEXT NOT NULL, send_at TEXT NOT NULL, sent_at TEXT, UNIQUE(chat_id, key));
CREATE INDEX IF NOT EXISTS points_company_id ON points(company_id);
CREATE INDEX IF NOT EXISTS audits_company_id ON audits(company_id);
CREATE INDEX IF NOT EXISTS audits_point_id ON audits(point_id);
CREATE INDEX IF NOT EXISTS tasks_company_id ON tasks(company_id);
CREATE INDEX IF NOT EXISTS tasks_point_id ON tasks(point_id);
CREATE INDEX IF NOT EXISTS photos_audit_item_id ON photos(audit_item_id);
CREATE INDEX IF NOT EXISTS photos_task_id ON photos(task_id);
CREATE INDEX IF NOT EXISTS photos_created_at ON photos(created_at);
CREATE INDEX IF NOT EXISTS expiry_reads_audit_item_id ON expiry_reads(audit_item_id);
DROP VIEW IF EXISTS point_list;
CREATE VIEW point_list AS
  SELECT p.*, u.email AS login FROM points p LEFT JOIN users u ON u.id=p.user_id;
DROP VIEW IF EXISTS task_list;
CREATE VIEW task_list AS
  SELECT t.*, p.user_id AS account_id, i.audit_id, a.sent_at FROM tasks t JOIN points p ON p.id=t.point_id
  JOIN audit_items i ON i.id=t.audit_item_id JOIN audits a ON a.id=i.audit_id;
"""


# Появились позже: в старую базу колонки добавляются при запуске, данные остаются на месте
ADDED = (("template_items", "key", "TEXT NOT NULL DEFAULT ''"), ("templates", "about", "TEXT NOT NULL DEFAULT ''"),
         ("templates", "features", "TEXT NOT NULL DEFAULT '{}'"), ("templates", "missing", "TEXT NOT NULL DEFAULT '[]'"), ("sessions", "chat_id", "INTEGER"))

# Их строки удаляют. Номер удалённой второй раз не выдаём, иначе старая вкладка запишет ответ в чужую проверку
COUNTED = ("audits", "template_items", "photos", "expiry_reads")


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def day_ago() -> str:
    return (datetime.fromisoformat(utcnow()) - timedelta(days=1)).isoformat(timespec="seconds")


def young(con: sqlite3.Connection, company_id: int) -> bool:
    """Сеть моложе суток. Новых сетей можно наделать много, поэтому доверия им меньше. Сеть для показа не в счёт."""
    return con.execute("SELECT 1 FROM companies WHERE id=? AND is_demo=0 AND created_at>?", (company_id, day_ago())).fetchone() is not None


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(config.DATA_DIR / "app.db", timeout=10, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


def _count_on(con: sqlite3.Connection) -> None:
    """База, созданная раньше: переносим эти таблицы в такие же, где номера только растут. Поменять на месте SQLite не умеет."""
    for table in COUNTED:
        made = con.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        if not made or "AUTOINCREMENT" in made["sql"]:
            continue
        fields = made["sql"][made["sql"].index("("):].replace("INTEGER PRIMARY KEY", "INTEGER PRIMARY KEY AUTOINCREMENT", 1)
        con.executescript(f"""PRAGMA foreign_keys=OFF; BEGIN IMMEDIATE;
            DROP VIEW IF EXISTS point_list; DROP VIEW IF EXISTS task_list;
            CREATE TABLE {table}_new{fields}; INSERT INTO {table}_new SELECT * FROM {table};
            DROP TABLE {table}; ALTER TABLE {table}_new RENAME TO {table}; COMMIT; PRAGMA foreign_keys=ON;""")


def init() -> None:
    (config.DATA_DIR / "photos").mkdir(parents=True, exist_ok=True)
    con = connect()
    try:
        con.execute("PRAGMA journal_mode=WAL")
        _count_on(con)
        con.executescript(SCHEMA)
        for table, column, kind in ADDED:
            if column not in {row["name"] for row in con.execute(f"PRAGMA table_info({table})")}:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
        con.executemany("UPDATE template_items SET question=? WHERE question=?", [(new, old) for old, new in RENAMED.items()])
        con.commit()
    finally:
        con.close()


def get_db() -> Iterator[sqlite3.Connection]:
    """Всё, что сделал один запрос, записывается целиком или не записывается вовсе."""
    con = connect()
    try:
        yield con
        con.commit()
    except BaseException:
        con.rollback()
        raise
    finally:
        con.close()


def lock(con: sqlite3.Connection) -> None:
    """Проверить и записать должен кто-то один: второе такое же нажатие подождёт и увидит результат первого."""
    if not con.in_transaction:
        con.execute("BEGIN IMMEDIATE")


def insert(con: sqlite3.Connection, table: str, **values) -> int:
    names = ",".join(values)
    marks = ",".join("?" * len(values))
    return con.execute(f"INSERT INTO {table}({names}) VALUES({marks})", tuple(values.values())).lastrowid
