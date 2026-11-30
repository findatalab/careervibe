"""Профили, резюме и база соискателей для работодателей."""
from __future__ import annotations

import re
from pathlib import Path

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    g,
    redirect,
    render_template,
    request,
    url_for,
)

from ..auth import company_for, current_user, is_admin, login_required, logout_user
from ..db import execute, insert, query, scalar, utcnow
from ..security import rate_limit, safe_next, store_upload
from ..services import boosts, notifications, plans
from ..services.audit import log_event
from ..utils import (
    like_pattern,
    normalize_skills,
    paginate,
    parse_int,
    validate_password,
)

bp = Blueprint("profiles", __name__)

NICKNAME_RE = re.compile(r"^[\w.\-]{3,32}$", re.UNICODE)
PROFILE_FIELDS = (
    "first_name",
    "last_name",
    "nickname",
    "headline",
    "bio",
    "university",
    "faculty",
    "graduation_year",
    "city",
    "skills",
    "telegram",
    "website",
)
RESUME_FIELDS = ("title", "summary", "experience", "education", "achievements", "skills")


# ---------------------------------------------------------------------------
# Публичный профиль
# ---------------------------------------------------------------------------
@bp.get("/profile/<int:user_id>")
def detail(user_id: int):
    user = query("SELECT * FROM users WHERE id = ?", (user_id,), one=True)
    if user is None or (not user["is_active"] and not is_admin()):
        abort(404)

    viewer = current_user()
    resume = query("SELECT * FROM resumes WHERE user_id = ?", (user_id,), one=True)
    questions = query(
        "SELECT q.id, q.title, q.created_at, "
        "(SELECT COALESCE(SUM(v.value), 0) FROM question_votes v WHERE v.question_id = q.id) AS votes "
        "FROM questions q WHERE q.user_id = ? ORDER BY q.created_at DESC LIMIT 5",
        (user_id,),
    )
    answers_count = scalar("SELECT COUNT(*) FROM answers WHERE user_id = ?", (user_id,))
    company = company_for(user) if user["role"] in {"employer", "university"} else None

    can_contact = False
    if viewer and viewer["id"] != user_id and viewer["role"] in {"employer", "university", "admin"}:
        viewer_company = company_for(viewer)
        can_contact = is_admin() or plans.can_see_contacts(viewer_company)
    return render_template(
        "profiles/detail.html",
        profile=user,
        resume=resume,
        questions=questions,
        answers_count=answers_count,
        company=company,
        can_contact=can_contact,
        is_me=bool(viewer and viewer["id"] == user_id),
    )


# ---------------------------------------------------------------------------
# Настройки профиля
# ---------------------------------------------------------------------------
@bp.route("/settings", methods=["GET", "POST"])
@login_required
def settings():
    user = g.user
    errors: dict[str, str] = {}
    if request.method == "POST":
        data = {field: (request.form.get(field) or "").strip() for field in PROFILE_FIELDS}
        data["first_name"] = data["first_name"][:60]
        data["last_name"] = data["last_name"][:60]
        data["nickname"] = data["nickname"][:32]
        data["headline"] = data["headline"][:120]
        data["bio"] = data["bio"][:2000]
        data["university"] = data["university"][:160]
        data["faculty"] = data["faculty"][:160]
        data["city"] = data["city"][:80]
        data["skills"] = ", ".join(normalize_skills(data["skills"], limit=12)).lower()
        data["telegram"] = data["telegram"].lstrip("@")[:64]
        data["website"] = data["website"][:200]

        if not data["first_name"]:
            errors["first_name"] = "Укажите имя."
        if not data["last_name"]:
            errors["last_name"] = "Укажите фамилию."
        if not NICKNAME_RE.match(data["nickname"]):
            errors["nickname"] = "3–32 символа: буквы, цифры, точка, дефис, подчёркивание."
        else:
            taken = query(
                "SELECT id FROM users WHERE nickname = ? AND id <> ?",
                (data["nickname"], user["id"]),
                one=True,
            )
            if taken:
                errors["nickname"] = "Этот никнейм уже занят."
        if data["website"] and not data["website"].startswith(("http://", "https://")):
            errors["website"] = "Ссылка должна начинаться с http:// или https://."
        year = parse_int(request.form.get("graduation_year"))
        if year is not None and not 1950 <= year <= 2035:
            errors["graduation_year"] = "Некорректный год выпуска."
        data["graduation_year"] = year

        if "avatar" in request.files and request.files["avatar"].filename:
            try:
                meta = store_upload(request.files["avatar"], images_only=True)
                old = user["avatar"]
                data["avatar"] = meta["stored_name"]
                if old and (Path(current_app.config["UPLOAD_DIR"]) / old).exists():
                    (Path(current_app.config["UPLOAD_DIR"]) / old).unlink(missing_ok=True)
            except ValueError as exc:
                errors["avatar"] = str(exc)

        if errors:
            return render_template("profiles/settings.html", profile={**dict(user), **data}, errors=errors)
        assignments = ", ".join(f"{key} = ?" for key in data)
        execute(f"UPDATE users SET {assignments} WHERE id = ?", [*data.values(), user["id"]])
        flash("Профиль сохранён.", "success")
        return redirect(url_for("profiles.settings"))

    return render_template("profiles/settings.html", profile=dict(user), errors={})


@bp.post("/settings/password")
@login_required
def password():
    rate_limit("password", 5, 900, by_user=True)
    from werkzeug.security import check_password_hash, generate_password_hash

    current = request.form.get("current_password") or ""
    new = request.form.get("new_password") or ""
    confirm = request.form.get("new_password_confirm") or ""
    if not check_password_hash(g.user["password_hash"], current):
        flash("Текущий пароль неверен.", "error")
    elif new != confirm:
        flash("Новый пароль и подтверждение не совпадают.", "error")
    else:
        error = validate_password(new)
        if error:
            flash(error, "error")
        else:
            execute(
                "UPDATE users SET password_hash = ? WHERE id = ?",
                (generate_password_hash(new), g.user["id"]),
            )
            log_event("user.password", "user", g.user["id"])
            flash("Пароль обновлён.", "success")
    return redirect(url_for("profiles.settings"))


@bp.post("/settings/delete")
@login_required
def delete_account():
    from ..auth import logout_user

    rate_limit("delete_account", 3, 3600, by_user=True)
    if (request.form.get("confirm") or "").strip().upper() != "УДАЛИТЬ":
        flash("Введите слово УДАЛИТЬ для подтверждения.", "error")
        return redirect(url_for("profiles.settings"))
    user_id = g.user["id"]
    execute(
        """UPDATE users SET is_active = 0, email = ?, nickname = ?, bio = '', telegram = '',
                  website = '', skills = '', avatar = NULL WHERE id = ?""",
        (f"deleted+{user_id}@careervibe.invalid", f"deleted-{user_id}", user_id),
    )
    execute("DELETE FROM resumes WHERE user_id = ?", (user_id,))
    log_event("user.delete", "user", user_id)
    logout_user()
    flash("Аккаунт удалён. Данные больше не отображаются на сайте.", "info")
    return redirect(url_for("public.home"))


# ---------------------------------------------------------------------------
# Резюме
# ---------------------------------------------------------------------------
@bp.route("/settings/resume", methods=["GET", "POST"])
@login_required
def resume():
    user = g.user
    if user["role"] != "student":
        flash("Резюме доступно соискателям.", "info")
        return redirect(url_for("profiles.settings"))
    current = query("SELECT * FROM resumes WHERE user_id = ?", (user["id"],), one=True)
    errors: dict[str, str] = {}
    data = dict(current) if current else {field: "" for field in RESUME_FIELDS}

    if request.method == "POST":
        data = {field: (request.form.get(field) or "").strip() for field in RESUME_FIELDS}
        data["title"] = data["title"][:120]
        data["summary"] = data["summary"][:1500]
        data["experience"] = data["experience"][:6000]
        data["education"] = data["education"][:3000]
        data["skills"] = ", ".join(normalize_skills(data["skills"], limit=15)).lower()
        data["achievements"] = data["achievements"][:3000]
        if len(data["title"]) < 3:
            errors["title"] = "Укажите желаемую позицию."
        if len(data["summary"]) < 30:
            errors["summary"] = "Расскажите о себе — не меньше 30 символов."
        if not data["skills"]:
            errors["skills"] = "Добавьте хотя бы один навык."
        if errors:
            return render_template("profiles/resume.html", resume_data=data, errors=errors)

        if current:
            assignments = ", ".join(f"{key} = ?" for key in data)
            execute(
                f"UPDATE resumes SET {assignments}, updated_at = ? WHERE user_id = ?",
                [*data.values(), utcnow(), user["id"]],
            )
        else:
            insert(
                "resumes",
                {**data, "user_id": user["id"], "created_at": utcnow(), "updated_at": utcnow()},
            )
        log_event("resume.save", "resume", user["id"])
        flash("Резюме сохранено.", "success")
        target = safe_next(request.form.get("next"), url_for("profiles.resume"))
        return redirect(target)

    return render_template("profiles/resume.html", resume_data=data, errors=errors)


# ---------------------------------------------------------------------------
# База соискателей
# ---------------------------------------------------------------------------
@bp.get("/talent")
@login_required
def talent():
    viewer = g.user
    if viewer["role"] not in {"employer", "university", "admin"}:
        abort(403)
    company = company_for(viewer)
    if not is_admin() and not plans.has_talent_db(company):
        return render_template("profiles/talent_locked.html", company=company)

    q = (request.args.get("q") or "").strip()[:120]
    city = (request.args.get("city") or "").strip()[:80]
    university = (request.args.get("university") or "").strip()[:120]
    year = parse_int(request.args.get("graduation_year"))

    where = ["u.role = 'student'", "u.is_active = 1", "r.user_id IS NOT NULL", "r.is_public = 1"]
    params: list = []
    if q:
        like = like_pattern(q)
        where.append(
            "(u.skills LIKE ? ESCAPE '\\' OR u.headline LIKE ? ESCAPE '\\' "
            "OR r.summary LIKE ? ESCAPE '\\' OR r.skills LIKE ? ESCAPE '\\')"
        )
        params += [like] * 4
    if city:
        where.append("u.city = ?")
        params.append(city)
    if university:
        where.append("u.university LIKE ? ESCAPE '\\'")
        params.append(f"%{university}%")
    if year:
        where.append("u.graduation_year = ?")
        params.append(year)
    where_sql = " AND ".join(where)

    total = scalar(
        f"SELECT COUNT(*) FROM users u JOIN resumes r ON r.user_id = u.id WHERE {where_sql}",
        params,
    )
    page = paginate(total, request.args.get("page"), current_app.config["ITEMS_PER_PAGE"])
    candidates = query(
        f"""
        SELECT u.*, r.title AS resume_title, r.summary AS resume_summary, r.skills AS resume_skills
          FROM users u JOIN resumes r ON r.user_id = u.id
         WHERE {where_sql}
         ORDER BY (u.boosted_until IS NOT NULL AND u.boosted_until > ?) DESC,
                  r.updated_at DESC
         LIMIT ? OFFSET ?
        """,
        [*params, utcnow(), page.limit, page.offset],
    )
    cities = [
        r["city"]
        for r in query(
            "SELECT DISTINCT city FROM users WHERE role = 'student' AND is_active = 1 AND city <> '' ORDER BY city"
        )
    ]
    return render_template(
        "profiles/talent.html",
        candidates=candidates,
        page_obj=page,
        cities=cities,
        filters={"q": q, "city": city, "university": university, "graduation_year": year},
        total=total,
        can_contact=is_admin() or plans.can_see_contacts(company),
        company=company,
    )


# ---------------------------------------------------------------------------
# Личный кабинет соискателя
# ---------------------------------------------------------------------------
@bp.get("/dashboard")
@login_required
def dashboard():
    if g.user["role"] in {"employer", "university"}:
        return redirect(url_for("employer.dashboard"))
    if is_admin():
        return redirect(url_for("admin.index"))

    resume = query("SELECT * FROM resumes WHERE user_id = ?", (g.user["id"],), one=True)
    applications = query(
        """
        SELECT a.*, v.title, v.id AS vacancy_id, c.name AS company_name
          FROM applications a
          JOIN vacancies v ON v.id = a.vacancy_id
          JOIN companies c ON c.id = v.company_id
         WHERE a.user_id = ?
         ORDER BY a.created_at DESC LIMIT 5
        """,
        (g.user["id"],),
    )
    completed = 0
    if resume:
        for field in ("title", "summary", "experience", "education", "skills"):
            if (resume[field] or "").strip():
                completed += 1
    completeness = round(completed / 5 * 100)

    recommendations = query(
        """
        SELECT v.*, c.name AS company_name, c.is_verified AS company_verified
          FROM vacancies v JOIN companies c ON c.id = v.company_id
         WHERE v.status = 'published'
           AND v.id NOT IN (SELECT vacancy_id FROM applications WHERE user_id = ?)
         ORDER BY (c.city = ?) DESC, (v.city = ?) DESC,
                  (v.boosted_until IS NOT NULL AND v.boosted_until > ?) DESC,
                  COALESCE(v.published_at, v.created_at) DESC
         LIMIT 3
        """,
        (g.user["id"], (g.user["city"] or ""), (g.user["city"] or ""), utcnow()),
    )
    assessments = query(
        "SELECT * FROM assessments WHERE user_id = ? ORDER BY created_at DESC LIMIT 3",
        (g.user["id"],),
    )
    return render_template(
        "profiles/dashboard.html",
        resume=resume,
        completeness=completeness,
        applications=applications,
        recommendations=recommendations,
        assessments=assessments,
        boosted=boosts.is_boosted(g.user["boosted_until"]),
    )


@bp.post("/boost/profile")
@login_required
def boost_profile():
    if g.user["role"] != "student":
        abort(403)
    rate_limit("boost_profile", 3, 3600, by_user=True)
    ok, message = boosts.boost_profile(g.user)
    flash(message, "success" if ok else "info")
    return redirect(url_for("profiles.dashboard"))


# ---------------------------------------------------------------------------
# Уведомления
# ---------------------------------------------------------------------------
@bp.get("/resume/print")
@login_required
def resume_print():
    """Версия резюме для печати и сохранения в PDF средствами браузера."""
    resume = query("SELECT * FROM resumes WHERE user_id = ?", (g.user["id"],), one=True)
    if resume is None:
        flash("Сначала заполните резюме.", "info")
        return redirect(url_for("profiles.resume"))
    return render_template("profiles/resume_print.html", resume=resume, profile=g.user)


@bp.get("/notifications")
@login_required
def notifications_page():
    items = notifications.all_for(g.user["id"], limit=100)
    return render_template("profiles/notifications.html", items=items)


@bp.post("/notifications/read")
@login_required
def notifications_read():
    notification_id = request.form.get("notification_id", type=int)
    notifications.mark_read(g.user["id"], notification_id)
    flash("Уведомления отмечены прочитанными.", "success")
    return redirect(safe_next(request.form.get("next"), url_for("profiles.notifications_page")))


# ---------------------------------------------------------------------------
# Безопасность сессии
# ---------------------------------------------------------------------------
@bp.post("/settings/sessions/revoke")
@login_required
def revoke_sessions():
    """Завершает сессии на других устройствах: версия сессии увеличивается."""
    execute(
        "UPDATE users SET session_version = session_version + 1, updated_at = ? WHERE id = ?",
        (utcnow(), g.user["id"]),
    )
    log_event("sessions.revoke", "user", g.user["id"])
    logout_user()
    flash("Все сессии завершены. Войдите заново.", "success")
    return redirect(url_for("auth.login"))
