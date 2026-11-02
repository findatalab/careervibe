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
from ..security import safe_next, store_upload
from ..services import boosts, plans
from ..services.audit import log_event
from ..utils import unique_slug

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
