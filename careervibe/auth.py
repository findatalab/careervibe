"""Аутентификация и роли."""
from __future__ import annotations

from functools import wraps

from flask import abort, g, redirect, request, session, url_for

from .db import query, utcnow


def load_current_user() -> None:
    from datetime import datetime, timezone

    g.user = None
    user_id = session.get("user_id")
    if not user_id:
        return
    row = query("SELECT * FROM users WHERE id = ? AND is_active = 1", (user_id,), one=True)
    if row is None:
        session.clear()
        return
    version = session.get("session_version")
    if version is not None and int(version) != int(row["session_version"] or 0):
        # Пароль изменили — старые сессии недействительны.
        session.clear()
        return
    g.user = row
    seen = session.get("_seen_at", 0)
    now = datetime.now(timezone.utc).timestamp()
    if now - float(seen or 0) > 300:
        from .db import execute

        execute("UPDATE users SET last_seen_at = ? WHERE id = ?", (utcnow(), row["id"]))
        session["_seen_at"] = now


def current_user():
    return getattr(g, "user", None)


def is_admin(user=None) -> bool:
    user = user or current_user()
    return bool(user and user["role"] == "admin")


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if current_user() is None:
            return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))
        return view(*args, **kwargs)

    return wrapped


def roles_required(*roles: str):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            user = current_user()
            if user is None:
                return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))
            if user["role"] not in roles:
                abort(403)
            return view(*args, **kwargs)

        return wrapped

    return decorator


def company_for(user=None):
    user = user or current_user()
    if not user:
        return None
    return query("SELECT * FROM companies WHERE owner_id = ? ORDER BY id LIMIT 1", (user["id"],), one=True)


def login_user(user) -> None:
    session.clear()
    session["user_id"] = user["id"]
    session["session_version"] = int(user["session_version"] or 0)
    session.permanent = True


def logout_user() -> None:
    session.clear()


def init_app(app) -> None:
    app.before_request(load_current_user)
