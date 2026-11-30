"""Работа с SQLite: соединение на запрос, миграции, помощники запросов."""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from flask import current_app, g

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"
MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"


def utcnow() -> str:
    """Текущее время в ISO-8601 (UTC) — единый формат для всей базы."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        db_path = current_app.config["DATABASE"]
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db_path, timeout=15, detect_types=sqlite3.PARSE_DECLTYPES)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.execute("PRAGMA cache_size = -32000")
        conn.execute("PRAGMA mmap_size = 134217728")
        g.db = conn
    return g.db


def close_db(exc: BaseException | None = None) -> None:
    db = g.pop("db", None)
    if db is not None:
        db.close()


def query(sql: str, args: tuple | list = (), *, one: bool = False):
    cur = get_db().execute(sql, args)
    rows = cur.fetchall()
    cur.close()
    if one:
        return rows[0] if rows else None
    return rows


def scalar(sql: str, args: tuple | list = (), default=0):
    row = query(sql, args, one=True)
    if row is None:
        return default
    return row[0]


def execute(sql: str, args: tuple | list = ()) -> int:
    db = get_db()
    cur = db.execute(sql, args)
    db.commit()
    last_id = cur.lastrowid
    cur.close()
    return last_id


def insert(table: str, values: dict) -> int:
    columns = ", ".join(values)
    placeholders = ", ".join("?" for _ in values)
    return execute(f"INSERT INTO {table} ({columns}) VALUES ({placeholders})", tuple(values.values()))


def update(table: str, values: dict, where: str, args: tuple | list = ()) -> None:
    assignments = ", ".join(f"{key} = ?" for key in values)
    execute(f"UPDATE {table} SET {assignments} WHERE {where}", tuple(values.values()) + tuple(args))


def init_db() -> None:
    """Создаёт схему с нуля. Для существующей базы используйте migrate()."""
    db_path = current_app.config["DATABASE"]
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        conn.commit()
    finally:
        conn.close()


COLUMN_GUARD = re.compile(r"^--\s*if-column-missing:\s*(\w+)\.(\w+)\s*$", re.MULTILINE)


def _column_exists(conn: sqlite3.Connection, table: str, column: str) -> bool:
    return any(row[1] == column for row in conn.execute(f"PRAGMA table_info({table})"))


def migrate() -> list[str]:
    """Применяет SQL-файлы из migrations/ по одному разу.

    Файл может начинаться строкой ``-- if-column-missing: таблица.колонка``:
    тогда он пропускается, если колонка уже есть в схеме (нужно для баз,
    созданных из schema.sql, где колонка объявлена сразу).
    """
    conn = sqlite3.connect(current_app.config["DATABASE"])
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "name TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    applied = {row[0] for row in conn.execute("SELECT name FROM schema_migrations")}
    executed: list[str] = []
    try:
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            if path.name in applied:
                continue
            text = path.read_text(encoding="utf-8")
            guard = COLUMN_GUARD.search(text)
            if guard and _column_exists(conn, guard.group(1), guard.group(2)):
                conn.execute(
                    "INSERT INTO schema_migrations (name, applied_at) VALUES (?, ?)",
                    (path.name, utcnow()),
                )
                conn.commit()
                executed.append(path.name)
                continue
            conn.executescript(text)
            conn.execute(
                "INSERT INTO schema_migrations (name, applied_at) VALUES (?, ?)",
                (path.name, utcnow()),
            )
            conn.commit()
            executed.append(path.name)
    finally:
        conn.close()
    return executed


def init_app(app) -> None:
    app.teardown_appcontext(close_db)
