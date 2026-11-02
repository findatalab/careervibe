"""Регистрация, вход и выход."""
from __future__ import annotations

import re
import sqlite3

from flask import Blueprint, flash, redirect, render_template, request, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from ..auth import current_user, login_user, logout_user
from ..db import insert, query, utcnow
from ..security import limiter, rate_limit, safe_next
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
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        if not limiter.hit(f"login-email:{email}", 6, 900):
            flash("Слишком много попыток входа. Попробуйте через 15 минут.", "error")
            return render_template("auth/login.html", email=email, next_url=next_url), 429

        user = query("SELECT * FROM users WHERE email = ?", (email,), one=True)
        if user is None or not check_password_hash(user["password_hash"], password):
            flash("Неверная почта или пароль.", "error")
            return render_template("auth/login.html", email=email, next_url=next_url), 401
        if not user["is_active"]:
            flash("Учётная запись заблокирована. Напишите в поддержку.", "error")
            return render_template("auth/login.html", email=email, next_url=next_url), 403

        login_user(user)
        log_event("login", "user", user["id"])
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
        rate_limit("register", 10, 3600)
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
                flash("Аккаунт создан. Заполните профиль, чтобы вас заметили.", "success")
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
