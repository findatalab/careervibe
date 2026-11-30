"""Регистрация, вход и выход."""
from __future__ import annotations

import re
import sqlite3

from flask import Blueprint, flash, g, redirect, render_template, request, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from ..auth import current_user, login_required, login_user, logout_user
from ..db import execute, insert, query, utcnow
from ..security import bot_guard, client_ip, rate_limit, safe_next
from ..services import mailer, throttle
from ..services.audit import log_event
from ..utils import is_email, normalize_skills, unique_slug, validate_password

bp = Blueprint("auth", __name__)


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user():
        return redirect(url_for("profiles.dashboard"))

    next_url = request.values.get("next", "")
    if request.method == "POST":
        rate_limit("login", 12, 900)
        if not bot_guard():
            flash("Не удалось отправить форму. Обновите страницу и попробуйте снова.", "error")
            return render_template("auth/login.html", email="", next_url=next_url), 400

        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        ip = client_ip()

        wait = throttle.lockout_seconds(email, ip)
        if wait > 0:
            minutes = max(1, (wait + 59) // 60)
            flash(f"Слишком много попыток входа. Повторите через {minutes} мин.", "error")
            return render_template("auth/login.html", email=email, next_url=next_url), 429

        user = query("SELECT * FROM users WHERE email = ?", (email,), one=True)
        if user is None or not check_password_hash(user["password_hash"], password):
            throttle.note_failure(email, ip)
            log_event("login_failed", "user", user["id"] if user else None, meta=f"ip={ip}")
            flash("Неверная почта или пароль.", "error")
            return render_template("auth/login.html", email=email, next_url=next_url), 401
        if not user["is_active"]:
            flash("Учётная запись заблокирована. Напишите в поддержку.", "error")
            return render_template("auth/login.html", email=email, next_url=next_url), 403

        throttle.note_success(email, ip)
        login_user(user)
        log_event("login", "user", user["id"])
        if not user["email_verified_at"]:
            flash("Подтвердите почту: ссылка отправлена при регистрации.", "warning")
        flash("Вы вошли в аккаунт.", "success")
        return redirect(safe_next(next_url, url_for("profiles.dashboard")))

    return render_template("auth/login.html", email="", next_url=next_url)


@bp.route("/register", methods=["GET", "POST"])
def register():
    if current_user():
        return redirect(url_for("profiles.dashboard"))

    form = {
        "account": request.form.get("account") or request.args.get("account") or "student",
        "first_name": (request.form.get("first_name") or "").strip(),
        "last_name": (request.form.get("last_name") or "").strip(),
        "nickname": (request.form.get("nickname") or "").strip(),
        "email": (request.form.get("email") or "").strip().lower(),
        "company_name": (request.form.get("company_name") or "").strip(),
        "kind": request.form.get("kind", "company"),
    }

    if request.method == "POST":
        rate_limit("register", 6, 3600)
        if not bot_guard():
            flash("Не удалось отправить форму. Обновите страницу и попробуйте снова.", "error")
            return render_template(
                "auth/register.html", form=form, skills_preview=normalize_skills(""), errors=[]
            ), 400
        errors: list[str] = []
        nickname = form["nickname"]
        email = form["email"]
        password = request.form.get("password") or ""
        confirm = request.form.get("password_confirm") or ""
        account = form["account"] if form["account"] in {"student", "employer"} else "student"

        if account == "employer" and len(form["company_name"]) < 2:
            errors.append("Укажите название компании или вуза.")
        if not form["first_name"] or len(form["first_name"]) > 60:
            errors.append("Укажите имя.")
        if len(form["last_name"]) > 60:
            errors.append("Фамилия слишком длинная.")
        if not is_email(email):
            errors.append("Укажите корректный адрес почты.")
        if not (3 <= len(nickname) <= 32) or not re.match(r"^[A-Za-zА-Яа-яЁё0-9_.-]+$", nickname):
            errors.append("Ник: 3–32 символа, буквы, цифры, точка, дефис или подчёркивание.")
        pwd_error = validate_password(password)
        if pwd_error:
            errors.append(pwd_error)
        if password != confirm:
            errors.append("Пароли не совпадают.")
        if not request.form.get("agree"):
            errors.append("Нужно согласие с правилами платформы.")

        if not errors:
            if query("SELECT 1 FROM users WHERE email = ?", (email,), one=True):
                errors.append("Аккаунт с такой почтой уже существует.")
            if query("SELECT 1 FROM users WHERE nickname = ?", (nickname,), one=True):
                errors.append("Этот ник уже занят.")

        if not errors:
            now = utcnow()
            try:
                user_id = insert(
                    "users",
                    {
                        "email": email,
                        "password_hash": generate_password_hash(password, method="scrypt"),
                        "role": "employer" if account == "employer" else "student",
                        "nickname": nickname,
                        "first_name": form["first_name"],
                        "last_name": form["last_name"],
                        "created_at": now,
                        "updated_at": now,
                    },
                )
            except sqlite3.IntegrityError:
                errors.append("Не удалось создать аккаунт: почта или ник уже используются.")
            else:
                if account == "employer":
                    slug = unique_slug(
                        form["company_name"],
                        lambda value: bool(query("SELECT 1 FROM companies WHERE slug = ?", (value,), one=True)),
                    )
                    insert(
                        "companies",
                        {
                            "owner_id": user_id,
                            "name": form["company_name"],
                            "slug": slug,
                            "kind": form["kind"] if form["kind"] in {"company", "university"} else "company",
                            "created_at": now,
                            "updated_at": now,
                        },
                    )
                user = query("SELECT * FROM users WHERE id = ?", (user_id,), one=True)
                login_user(user)
                log_event("register", "user", user_id, meta=f"account={account}")
                if mailer.send_verification(user):
                    flash("Аккаунт создан. Мы отправили ссылку для подтверждения почты.", "success")
                else:
                    flash("Аккаунт создан. Письмо с подтверждением отправить не удалось.", "warning")
                if account == "employer":
                    return redirect(url_for("employer.company_edit"))
                return redirect(url_for("profiles.settings"))

        for error in errors:
            flash(error, "error")

    return render_template(
        "auth/register.html",
        form=form,
        skills_preview=normalize_skills(""),
        errors=[],
    )


@bp.post("/logout")
def logout():
    user = current_user()
    if user:
        log_event("logout", "user", user["id"])
    logout_user()
    flash("Вы вышли из аккаунта.", "info")
    return redirect(url_for("public.home"))


@bp.get("/verify/<token>")
def verify_email(token: str):
    """Подтверждение адреса почты по ссылке из письма."""
    user_id = mailer.consume_token(token, "verify")
    if user_id is None:
        flash("Ссылка недействительна или устарела. Запросите новую в кабинете.", "error")
        return redirect(url_for("auth.login"))

    now = utcnow()
    execute(
        "UPDATE users SET email_verified_at = ?, updated_at = ? WHERE id = ?",
        (now, now, user_id),
    )
    log_event("email_verified", "user", user_id)
    flash("Почта подтверждена.", "success")
    if current_user() and current_user()["id"] == user_id:
        return redirect(url_for("profiles.dashboard"))
    return redirect(url_for("auth.login"))


@bp.post("/verify/resend")
@login_required
def resend_verification():
    """Повторная отправка письма с подтверждением."""
    if g.user["email_verified_at"]:
        flash("Почта уже подтверждена.", "info")
        return redirect(url_for("profiles.dashboard"))
    rate_limit("verify-resend", 3, 900)
    if mailer.send_verification(g.user):
        flash("Письмо отправлено. Проверьте почту и папку «Спам».", "success")
    else:
        flash("Не удалось отправить письмо. Попробуйте позже.", "error")
    return redirect(safe_next(request.referrer, url_for("profiles.dashboard")))


@bp.route("/password/forgot", methods=["GET", "POST"])
def forgot_password():
    """Запрос ссылки для восстановления пароля."""
    if current_user():
        return redirect(url_for("profiles.dashboard"))

    if request.method == "POST":
        rate_limit("password-forgot", 5, 3600)
        email = (request.form.get("email") or "").strip().lower()
        user = query("SELECT * FROM users WHERE email = ?", (email,), one=True) if is_email(email) else None
        if user and user["is_active"]:
            mailer.send_password_reset(user)
            log_event("password_reset_requested", "user", user["id"])
        # Ответ одинаковый, чтобы нельзя было проверить наличие адреса.
        flash("Если такая почта есть в системе, письмо со ссылкой отправлено.", "success")
        return redirect(url_for("auth.login"))

    return render_template("auth/forgot.html")


@bp.route("/password/reset/<token>", methods=["GET", "POST"])
def reset_password(token: str):
    """Установка нового пароля по ссылке из письма."""
    row = mailer.peek_token(token, "reset")
    if row is None:
        flash("Ссылка недействительна или устарела. Запросите восстановление снова.", "error")
        return redirect(url_for("auth.forgot_password"))

    if request.method == "POST":
        password = request.form.get("password") or ""
        confirm = request.form.get("password_confirm") or ""
        error = validate_password(password)
        if error is None and password != confirm:
            error = "Пароли не совпадают."
        if error:
            return render_template("auth/reset.html", token=token, error=error, email=row["email"]), 400

        user_id = mailer.consume_token(token, "reset")
        if user_id is None:
            flash("Ссылка уже использована. Запросите восстановление снова.", "error")
            return redirect(url_for("auth.forgot_password"))

        execute(
            "UPDATE users SET password_hash = ?, session_version = session_version + 1, "
            "updated_at = ? WHERE id = ?",
            (generate_password_hash(password, method="scrypt"), utcnow(), user_id),
        )
        log_event("password_reset", "user", user_id)
        flash("Пароль изменён. Войдите с новым паролем.", "success")
        return redirect(url_for("auth.login"))

    return render_template("auth/reset.html", token=token, error=None, email=row["email"])
