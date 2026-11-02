"""Вход по учётной записи Финансового университета (OIDC).

Интеграция включается только при заполненных FA_SSO_* переменных. Без
конфигурации маршруты отвечают 404, поэтому забыть выключить её нельзя.
"""
from __future__ import annotations

import json
import secrets
import urllib.parse
import urllib.request

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    request,
    session,
    url_for,
)
from werkzeug.security import generate_password_hash

from ..auth import current_user, login_user
from ..db import insert, query, utcnow
from ..services.audit import log_event
from ..utils import slugify

bp = Blueprint("sso", __name__, url_prefix="/auth/fa")


def configured() -> bool:
    keys = (
        "FA_SSO_ENABLED",
        "FA_SSO_CLIENT_ID",
        "FA_SSO_CLIENT_SECRET",
        "FA_SSO_AUTHORIZE_URL",
        "FA_SSO_TOKEN_URL",
        "FA_SSO_USERINFO_URL",
    )
    return all(current_app.config.get(key) for key in keys)


@bp.get("")
def start():
    if not configured():
        abort(404)
    if current_user():
        return redirect(url_for("profiles.dashboard"))
    state = secrets.token_urlsafe(24)
    session["fa_state"] = state
    params = {
        "response_type": "code",
        "client_id": current_app.config["FA_SSO_CLIENT_ID"],
        "redirect_uri": url_for("sso.callback", _external=True),
        "scope": current_app.config.get("FA_SSO_SCOPE") or "openid email profile",
        "state": state,
    }
    return redirect(f"{current_app.config['FA_SSO_AUTHORIZE_URL']}?{urllib.parse.urlencode(params)}")


@bp.get("/callback")
def callback():
    if not configured():
        abort(404)
    if request.args.get("error"):
        flash("Вход через ФА ID отменён.", "warning")
        return redirect(url_for("auth.login"))
    state = request.args.get("state") or ""
    if not state or not secrets.compare_digest(state, session.pop("fa_state", "")):
        abort(400, description="Некорректный state")
    code = request.args.get("code") or ""
    if not code:
        abort(400, description="Не передан код авторизации")

    token_data = urllib.parse.urlencode(
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": url_for("sso.callback", _external=True),
            "client_id": current_app.config["FA_SSO_CLIENT_ID"],
            "client_secret": current_app.config["FA_SSO_CLIENT_SECRET"],
        }
    ).encode()
    token_request = urllib.request.Request(
        current_app.config["FA_SSO_TOKEN_URL"],
        data=token_data,
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(token_request, timeout=15) as response:
        tokens = json.loads(response.read().decode("utf-8"))

    info_request = urllib.request.Request(
        current_app.config["FA_SSO_USERINFO_URL"],
        headers={"Authorization": f"Bearer {tokens['access_token']}", "Accept": "application/json"},
    )
    with urllib.request.urlopen(info_request, timeout=15) as response:
        info = json.loads(response.read().decode("utf-8"))

    email = (info.get("email") or "").strip().lower()
    if not email or "@" not in email:
        flash("Сервис ФА ID не вернул адрес почты.", "error")
        return redirect(url_for("auth.login"))

    user = query("SELECT * FROM users WHERE email = ?", (email,), one=True)
    if user is None:
        nickname = slugify(info.get("preferred_username") or email.split("@")[0])[:24] or "student"
        base, counter = nickname, 1
        while query("SELECT 1 FROM users WHERE nickname = ?", (nickname,), one=True):
            counter += 1
            nickname = f"{base}{counter}"
        user_id = insert(
            "users",
            {
                "email": email,
                "password_hash": generate_password_hash(secrets.token_urlsafe(32)),
                "role": "student",
                "nickname": nickname,
                "first_name": (info.get("given_name") or "")[:60],
                "last_name": (info.get("family_name") or "")[:60],
                "created_at": utcnow(),
                "updated_at": utcnow(),
            },
        )
        log_event("user.sso_create", "user", user_id, {"provider": "fa_id"})
        user = query("SELECT * FROM users WHERE id = ?", (user_id,), one=True)

    if not user["is_active"]:
        flash("Учётная запись заблокирована.", "error")
        return redirect(url_for("auth.login"))
    login_user(user)
    log_event("login.sso", "user", user["id"], {"provider": "fa_id"})
    flash("Вы вошли через ФА ID.", "success")
    return redirect(url_for("profiles.dashboard"))
