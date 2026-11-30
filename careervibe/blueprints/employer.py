"""Кабинет работодателя и вуза: компания, вакансии, тарифы."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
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

from ..auth import company_for, is_admin, login_required, roles_required
from ..db import execute, insert, query, scalar, utcnow
from ..domain import APPLICATION_STATUSES, COMPANY_KINDS
from ..security import rate_limit, safe_next, store_upload
from ..services import boosts, notifications, plans
from ..services.audit import log_event
from ..utils import like_pattern, unique_slug

bp = Blueprint("employer", __name__, url_prefix="/employer")


def _company_required():
    company = company_for(g.user)
    if company is None:
        flash("Заполните профиль компании — без него нельзя публиковать вакансии.", "warning")
        return None
    return company


@bp.get("")
@login_required
@roles_required("employer", "university", "admin")
def dashboard():
    company = company_for(g.user)
    if company is None:
        return redirect(url_for("employer.company_edit"))
    stats = {
        "active_vacancies": scalar(
            "SELECT COUNT(*) FROM vacancies WHERE company_id = ? AND status = 'published'",
            (company["id"],),
        ),
        "total_vacancies": scalar("SELECT COUNT(*) FROM vacancies WHERE company_id = ?", (company["id"],)),
        "applications": scalar(
            "SELECT COUNT(*) FROM applications a JOIN vacancies v ON v.id = a.vacancy_id "
            "WHERE v.company_id = ?",
            (company["id"],),
        ),
        "new_applications": scalar(
            "SELECT COUNT(*) FROM applications a JOIN vacancies v ON v.id = a.vacancy_id "
            "WHERE v.company_id = ? AND a.status = 'new'",
            (company["id"],),
        ),
        "views": scalar("SELECT COALESCE(SUM(views), 0) FROM vacancies WHERE company_id = ?", (company["id"],)),
    }
    recent = query(
        """
        SELECT a.*, v.title AS vacancy_title, v.id AS vacancy_id,
               u.nickname, u.first_name, u.last_name, u.university
          FROM applications a
          JOIN vacancies v ON v.id = a.vacancy_id
          JOIN users u ON u.id = a.user_id
         WHERE v.company_id = ?
         ORDER BY a.created_at DESC LIMIT 6
        """,
        (company["id"],),
    )
    return render_template(
        "employer/dashboard.html",
        company=company,
        stats=stats,
        recent=recent,
        plan=plans.plan_of(company),
        plan_active=plans.has_talent_db(company),
        statuses=APPLICATION_STATUSES,
    )


@bp.route("/company", methods=["GET", "POST"])
@login_required
@roles_required("employer", "university", "admin")
def company_edit():
    company = company_for(g.user)
    errors: dict[str, str] = {}
    data = dict(company) if company else {
        "name": "",
        "kind": "company",
        "legal_name": "",
        "inn": "",
        "industry": "",
        "size": "",
        "city": "",
        "website": "",
        "description": "",
    }

    if request.method == "POST":
        data = {
            "name": (request.form.get("name") or "").strip()[:120],
            "kind": request.form.get("kind") if request.form.get("kind") in COMPANY_KINDS else "company",
            "legal_name": (request.form.get("legal_name") or "").strip()[:200],
            "inn": (request.form.get("inn") or "").strip()[:12],
            "industry": (request.form.get("industry") or "").strip()[:80],
            "size": (request.form.get("size") or "").strip()[:40],
            "city": (request.form.get("city") or "").strip()[:80],
            "website": (request.form.get("website") or "").strip()[:200],
            "description": (request.form.get("description") or "").strip()[:4000],
        }
        if len(data["name"]) < 2:
            errors["name"] = "Укажите название компании или вуза."
        if data["inn"] and not re.fullmatch(r"\d{10}|\d{12}", data["inn"]):
            errors["inn"] = "ИНН — 10 или 12 цифр."
        if data["website"] and not data["website"].startswith(("http://", "https://")):
            errors["website"] = "Ссылка должна начинаться с http:// или https://."

        if "logo" in request.files and request.files["logo"].filename:
            try:
                meta = store_upload(request.files["logo"], images_only=True)
                if company and company["logo"]:
                    old = Path(current_app.config["UPLOAD_DIR"]) / company["logo"]
                    old.unlink(missing_ok=True)
                data["logo"] = meta["stored_name"]
            except ValueError as exc:
                errors["logo"] = str(exc)
        elif company:
            data["logo"] = company["logo"]

        if errors:
            return render_template("employer/company.html", company=company, data=data, errors=errors)

        now = utcnow()
        if company:
            assignments = ", ".join(f"{key} = ?" for key in data)
            execute(
                f"UPDATE companies SET {assignments}, updated_at = ? WHERE id = ?",
                [*data.values(), now, company["id"]],
            )
            log_event("company.update", "company", company["id"])
            flash("Профиль компании обновлён.", "success")
        else:
            company_id = insert(
                "companies",
                {
                    **data,
                    "owner_id": g.user["id"],
                    "slug": unique_slug(
                        data["name"],
                        lambda value: bool(query("SELECT 1 FROM companies WHERE slug = ?", (value,), one=True)),
                    ),
                    "plan": "free",
                    "is_verified": 0,
                    "created_at": now,
                    "updated_at": now,
                },
            )
            log_event("company.create", "company", company_id)
            flash("Профиль компании создан.", "success")
        return redirect(url_for("employer.company_edit"))

    return render_template("employer/company.html", company=company, data=data, errors={})


@bp.get("/vacancies")
@login_required
@roles_required("employer", "university", "admin")
def vacancies():
    company = _company_required()
    if company is None:
        return redirect(url_for("employer.company_edit"))
    rows = query(
        """
        SELECT v.*, (SELECT COUNT(*) FROM applications a WHERE a.vacancy_id = v.id) AS applications,
               (SELECT COUNT(*) FROM applications a WHERE a.vacancy_id = v.id AND a.status = 'new') AS new_applications
          FROM vacancies v
         WHERE v.company_id = ?
         ORDER BY v.created_at DESC
        """,
        (company["id"],),
    )
    return render_template(
        "employer/vacancies.html",
        company=company,
        vacancies=rows,
        plan=plans.plan_of(company),
        active_count=plans.active_vacancies(company["id"]),
    )


@bp.get("/billing")
@login_required
@roles_required("employer", "university", "admin")
def billing():
    company = _company_required()
    if company is None:
        return redirect(url_for("employer.company_edit"))
    return render_template(
        "employer/billing.html",
        company=company,
        plans=plans.PLANS,
        current=plans.plan_of(company),
        payments=boosts.payments_enabled(),
        used_boosts=boosts.monthly_boosts_used(company["id"]),
    )


@bp.post("/billing/activate")
@login_required
@roles_required("employer", "university", "admin")
def activate_plan():
    company = _company_required()
    if company is None:
        return redirect(url_for("employer.company_edit"))
    plan_key = request.form.get("plan") or ""
    if plan_key not in plans.PLANS:
        abort(400)
    if not boosts.payments_enabled():
        flash("Онлайн-оплата ещё не подключена. Напишите нам, чтобы подключить тариф.", "warning")
        return redirect(url_for("employer.billing"))
    if plan_key == "free":
        execute("UPDATE companies SET plan = 'free', plan_until = NULL, updated_at = ? WHERE id = ?", (utcnow(), company["id"]))
        flash("Тариф изменён на базовый.", "success")
    else:
        until = (datetime.now(timezone.utc) + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
        execute(
            "UPDATE companies SET plan = ?, plan_until = ?, updated_at = ? WHERE id = ?",
            (plan_key, until, utcnow(), company["id"]),
        )
        flash(
            f"Демо-режим: тариф «{plans.PLANS[plan_key]['name']}» активирован на 30 дней без списания.",
            "info",
        )
    log_event("company.plan", "company", company["id"], {"plan": plan_key})
    return redirect(url_for("employer.billing"))


@bp.post("/boost/<int:vacancy_id>")
@login_required
@roles_required("employer", "university", "admin")
def boost_vacancy(vacancy_id: int):
    company = _company_required()
    if company is None:
        return redirect(url_for("employer.company_edit"))
    vacancy = query("SELECT * FROM vacancies WHERE id = ?", (vacancy_id,), one=True)
    if vacancy is None:
        abort(404)
    if vacancy["company_id"] != company["id"] and not is_admin():
        abort(403)
    ok, message = boosts.boost_vacancy(vacancy, company, plans.plan_of(company))
    flash(message, "success" if ok else "warning")
    return redirect(safe_next(request.form.get("next"), url_for("employer.vacancies")))


# ---------------------------------------------------------------------------
# Аналитика откликов
# ---------------------------------------------------------------------------
@bp.get("/analytics")
@login_required
@roles_required("employer", "university", "admin")
def analytics():
    company = _company_required()
    if company is None:
        return redirect(url_for("employer.company_edit"))

    rows = query(
        """
        SELECT v.id, v.title, v.status, v.views,
               COUNT(a.id) AS applications,
               SUM(CASE WHEN a.status IN ('shortlisted', 'invited') THEN 1 ELSE 0 END) AS shortlisted,
               SUM(CASE WHEN a.status = 'invited' THEN 1 ELSE 0 END) AS invited,
               AVG(a.match_score) AS avg_score
          FROM vacancies v
          LEFT JOIN applications a ON a.vacancy_id = v.id
         WHERE v.company_id = ?
         GROUP BY v.id
         ORDER BY applications DESC, v.views DESC
         LIMIT 50
        """,
        (company["id"],),
    )
    totals = {
        "views": sum(row["views"] or 0 for row in rows),
        "applications": sum(row["applications"] or 0 for row in rows),
        "shortlisted": sum(row["shortlisted"] or 0 for row in rows),
        "invited": sum(row["invited"] or 0 for row in rows),
    }
    totals["conversion"] = round(totals["applications"] / totals["views"] * 100) if totals["views"] else 0

    since = (datetime.now(timezone.utc) - timedelta(days=29)).strftime("%Y-%m-%d")
    by_day = query(
        """
        SELECT substr(a.created_at, 1, 10) AS day, COUNT(*) AS total
          FROM applications a
          JOIN vacancies v ON v.id = a.vacancy_id
         WHERE v.company_id = ? AND a.created_at >= ?
         GROUP BY day ORDER BY day
        """,
        (company["id"], since),
    )
    counts = {row["day"]: row["total"] for row in by_day}
    days = []
    for offset in range(29, -1, -1):
        day = (datetime.now(timezone.utc) - timedelta(days=offset)).strftime("%Y-%m-%d")
        days.append({"day": day, "total": counts.get(day, 0), "label": day[8:10] + "." + day[5:7]})
    peak = max([item["total"] for item in days] + [1])

    return render_template(
        "employer/analytics.html",
        company=company,
        rows=rows,
        totals=totals,
        days=days,
        peak=peak,
    )


# ---------------------------------------------------------------------------
# Кабинет вуза: свои студенты
# ---------------------------------------------------------------------------
@bp.get("/students")
@login_required
@roles_required("university", "admin")
def students():
    company = _company_required()
    if company is None:
        return redirect(url_for("employer.company_edit"))

    q = (request.args.get("q") or "").strip()
    year = request.args.get("year", type=int)
    city = (request.args.get("city") or "").strip()

    conditions = ["u.role = 'student'", "u.is_active = 1", "u.university = ?"]
    params: list = [company["name"]]
    if q:
        conditions.append("(u.first_name LIKE ? ESCAPE '\\' OR u.last_name LIKE ? ESCAPE '\\' OR u.nickname LIKE ? ESCAPE '\\')")
        params += [like_pattern(q)] * 3
    if year:
        conditions.append("u.graduation_year = ?")
        params.append(year)
    if city:
        conditions.append("u.city = ?")
        params.append(city)

    where = " AND ".join(conditions)
    rows = query(
        f"""
        SELECT u.id, u.nickname, u.first_name, u.last_name, u.university, u.faculty,
               u.graduation_year, u.city, u.skills, u.headline, u.avatar, u.last_seen_at,
               r.title AS resume_title, r.skills AS resume_skills
          FROM users u
          LEFT JOIN resumes r ON r.user_id = u.id
         WHERE {where}
         ORDER BY (u.last_seen_at IS NOT NULL) DESC, u.last_seen_at DESC, u.id DESC
         LIMIT 200
        """,
        tuple(params),
    )
    cities = query(
        "SELECT DISTINCT city FROM users WHERE role = 'student' AND university = ? AND city != '' ORDER BY city",
        (company["name"],),
    )
    years = query(
        "SELECT DISTINCT graduation_year FROM users WHERE role = 'student' AND university = ? "
        "AND graduation_year IS NOT NULL ORDER BY graduation_year DESC",
        (company["name"],),
    )
    vacancies = query(
        "SELECT id, title FROM vacancies WHERE company_id = ? AND status = 'published' ORDER BY id DESC",
        (company["id"],),
    )
    return render_template(
        "employer/students.html",
        company=company,
        students=rows,
        cities=[row["city"] for row in cities],
        years=[row["graduation_year"] for row in years],
        vacancies=vacancies,
        filters={"q": q, "year": year, "city": city},
    )


@bp.get("/students.csv")
@login_required
@roles_required("university", "admin")
def students_csv():
    company = company_for(g.user)
    if company is None:
        abort(404)
    rows = query(
        """
        SELECT u.first_name, u.last_name, u.nickname, u.university, u.faculty,
               u.graduation_year, u.city, u.skills, u.email, r.title AS resume_title
          FROM users u LEFT JOIN resumes r ON r.user_id = u.id
         WHERE u.role = 'student' AND u.is_active = 1 AND u.university = ?
         ORDER BY u.last_name, u.first_name
        """,
        (company["name"],),
    )

    def cell(value) -> str:
        text = "" if value is None else str(value)
        return '"' + text.replace('"', '""') + '"'

    header = ["Фамилия", "Имя", "Ник", "Вуз", "Факультет", "Год выпуска", "Город", "Навыки", "Почта", "Резюме"]
    lines = [";".join(header)]
    for row in rows:
        lines.append(";".join(cell(row[key]) for key in row.keys()))  # noqa: SIM118 — sqlite3.Row
    body = "\ufeff" + "\r\n".join(lines)
    response = current_app.response_class(body, mimetype="text/csv; charset=utf-8")
    response.headers["Content-Disposition"] = f'attachment; filename="{company["slug"]}-students.csv"'
    return response


@bp.post("/students/recommend")
@login_required
@roles_required("university", "admin")
def recommend_vacancy():
    company = _company_required()
    if company is None:
        return redirect(url_for("employer.company_edit"))
    rate_limit("recommend", 20, 3600, by_user=True)
    vacancy_id = request.form.get("vacancy_id", type=int)
    vacancy = query(
        "SELECT id, title FROM vacancies WHERE id = ? AND company_id = ? AND status = 'published'",
        (vacancy_id, company["id"]),
        one=True,
    )
    if vacancy is None:
        abort(404)
    recipients = query(
        "SELECT id FROM users WHERE role = 'student' AND is_active = 1 AND university = ? LIMIT 1000",
        (company["name"],),
    )
    sent = notifications.notify_many(
        [row["id"] for row in recipients],
        f"Вакансия для студентов {company['name']}",
        body=f"Карьерный центр рекомендует: «{vacancy['title']}».",
        url=url_for("jobs.detail", vacancy_id=vacancy["id"]),
        kind="recommendation",
    )
    log_event("university.recommend", "vacancy", vacancy["id"], {"students": sent})
    flash(f"Рекомендация отправлена студентам: {sent}.", "success")
    return redirect(url_for("employer.students"))
