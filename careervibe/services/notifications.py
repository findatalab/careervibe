"""Внутренние уведомления: события откликов, ответов и модерации."""
from __future__ import annotations

from ..db import execute, insert, query, scalar, utcnow

MAX_TITLE = 160
MAX_BODY = 600


def notify(user_id: int | None, title: str, *, body: str = "", url: str = "", kind: str = "info") -> int | None:
    """Создаёт уведомление. Себе по умолчанию ничего не пишем — решает вызывающий."""
    if not user_id:
        return None
    return insert(
        "notifications",
        {
            "user_id": int(user_id),
            "kind": (kind or "info")[:32],
            "title": (title or "")[:MAX_TITLE],
            "body": (body or "")[:MAX_BODY],
            "url": (url or "")[:300],
            "is_read": 0,
            "created_at": utcnow(),
        },
    )


def unread_count(user_id: int | None) -> int:
    if not user_id:
        return 0
    return int(
        scalar("SELECT COUNT(*) FROM notifications WHERE user_id = ? AND is_read = 0", (int(user_id),), default=0)
    )


def recent(user_id: int, limit: int = 10):
    return query(
        "SELECT * FROM notifications WHERE user_id = ? ORDER BY id DESC LIMIT ?",
        (int(user_id), int(limit)),
    )


def all_for(user_id: int, limit: int = 100):
    return query(
        "SELECT * FROM notifications WHERE user_id = ? ORDER BY id DESC LIMIT ?",
        (int(user_id), int(limit)),
    )


def mark_read(user_id: int, notification_id: int | None = None) -> None:
    if notification_id:
        execute(
            "UPDATE notifications SET is_read = 1 WHERE user_id = ? AND id = ?",
            (int(user_id), int(notification_id)),
        )
    else:
        execute("UPDATE notifications SET is_read = 1 WHERE user_id = ?", (int(user_id),))


def notify_many(user_ids, title: str, *, body: str = "", url: str = "", kind: str = "info") -> int:
    """Рассылка уведомления списку получателей. Возвращает число доставленных."""
    sent = 0
    for user_id in user_ids:
        if notify(user_id, title, body=body, url=url, kind=kind):
            sent += 1
    return sent
