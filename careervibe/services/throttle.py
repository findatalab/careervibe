"""Учёт неудачных входов и блокировка подбора пароля.

Счётчики живут в SQLite, поэтому переживают перезапуск процесса и работают
при нескольких воркерах gunicorn. Окно — 15 минут: для одного адреса почты
допускается 5 неудач, для одного IP — 20.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ..db import execute, query, scalar

WINDOW_MINUTES = 15
EMAIL_LIMIT = 5
IP_LIMIT = 20
KEEP_DAYS = 7


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def _count(field: str, value: str, since: str) -> int:
    return int(
        scalar(
            f"SELECT COUNT(*) FROM login_attempts WHERE {field} = ? AND ok = 0 AND created_at >= ?",
            (value, since),
            default=0,
        )
    )


def note_failure(email: str, ip: str) -> None:
    """Фиксирует неудачную попытку входа."""
    now = _now()
    execute(
        "INSERT INTO login_attempts (email, ip, ok, created_at) VALUES (?, ?, 0, ?)",
        ((email or "")[:200], (ip or "")[:64], _iso(now)),
    )
    # Раз в ~50 записей чистим устаревшие, чтобы таблица не росла бесконечно.
    if int(scalar("SELECT COUNT(*) FROM login_attempts", default=0)) % 50 == 0:
        execute(
            "DELETE FROM login_attempts WHERE created_at < ?",
            (_iso(now - timedelta(days=KEEP_DAYS)),),
        )


def note_success(email: str, ip: str) -> None:
    """Успешный вход снимает блокировку с адреса почты."""
    execute(
        "DELETE FROM login_attempts WHERE email = ? AND ok = 0",
        ((email or "")[:200],),
    )


def lockout_seconds(email: str, ip: str) -> int:
    """Сколько секунд ещё нельзя пытаться войти (0 — можно)."""
    since = _iso(_now() - timedelta(minutes=WINDOW_MINUTES))
    email_failures = _count("email", (email or "")[:200], since) if email else 0
    ip_failures = _count("ip", (ip or "")[:64], since) if ip else 0

    if email_failures < EMAIL_LIMIT and ip_failures < IP_LIMIT:
        return 0

    field, value = ("email", (email or "")[:200]) if email_failures >= EMAIL_LIMIT else ("ip", (ip or "")[:64])
    last = query(
        f"SELECT created_at FROM login_attempts WHERE {field} = ? AND ok = 0 "
        f"ORDER BY id DESC LIMIT 1",
        (value,),
        one=True,
    )
    if last is None:
        return 0
    try:
        moment = datetime.strptime(last["created_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return WINDOW_MINUTES * 60
    remaining = int((moment + timedelta(minutes=WINDOW_MINUTES) - _now()).total_seconds())
    return max(0, remaining)
