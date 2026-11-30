"""Администрирование: жалобы, пользователи, компании, вакансии, журнал."""
from __future__ import annotations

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

from ..auth import login_required, roles_required
from ..db import execute, query, scalar, utcnow
from ..domain import ROLES
from ..security import rate_limit
from ..services.audit import log_event
from ..utils import like_pattern, paginate

bp = Blueprint("admin", __name__, url_prefix="/admin")

REPORT_REASONS = {
    "spam": "Спам или реклама",
    "abuse": "Оскорбления и травля",
    "fraud": "Мошенничество",
    "wrong": "Не по теме",
    "other": "Другое",
}


def _title_for(entity_type: str, entity_id: int) -> str:
    table = {
        "question": ("questions", "title"),
        "answer": ("answers", "content"),
        "vacancy": ("vacancies", "title"),
        "user": ("users", "nickname"),
    }.get(entity_type)
    if not table:
        return "—"
    row = query(f"SELECT {table[1]} AS value FROM {table[0]} WHERE id = ?", (entity_id,), one=True)
    if row is None:
        return "удалено"
    value = (row["value"] or "").strip().replace("\n", " ")
    return value[:90] + ("…" if len(value) > 90 else "")


@bp.get("")
@login_required
@roles_required("admin")
def index():
    stats = {
        "users": scalar("SELECT COUNT(*) FROM users WHERE is_active = 1"),
        "students": scalar("SELECT COUNT(*) FROM users WHERE role = 'student' AND is_active = 1"),
        "employers": scalar("SELECT COUNT(*) FROM companies"),
        "vacancies": scalar("SELECT COUNT(*) FROM vacancies WHERE status = 'published'"),
        "applications": scalar("SELECT COUNT(*) FROM applications"),
        "questions": scalar("SELECT COUNT(*) FROM questions"),
        "open_reports": scalar("SELECT COUNT(*) FROM reports WHERE status = 'open'"),
    }
    recent_reports = query(
        "SELECT * FROM reports WHERE status = 'open' ORDER BY created_at DESC LIMIT 5"
    )
    return render_template("admin/index.html", stats=stats, recent_reports=recent_reports)


@bp.get("/reports")
@login_required
@roles_required("admin")
def reports():
    status = request.args.get("status") or "open"
    if status not in {"open", "resolved", "rejected", "all"}:
        status = "open"
    where = "" if status == "all" else "WHERE status = ?"
    args = () if status == "all" else (status,)
    total = scalar(f"SELECT COUNT(*) FROM reports {where}", args)
    page = paginate(total, request.args.get("page"), current_app.config["ITEMS_PER_PAGE"])
    rows = query(
        f"SELECT * FROM reports {where} ORDER BY created_at DESC LIMIT ? OFFSET ?",
        [*args, page.limit, page.offset],
    )
    items = [
        {
            "report": row,
            "title": _title_for(row["entity_type"], row["entity_id"]),
            "reason": REPORT_REASONS.get(row["reason"], row["reason"]),
        }
        for row in rows
    ]
    return render_template("admin/reports.html", items=items, page_obj=page, status=status, total=total)


@bp.post("/reports/<int:report_id>")
@login_required
@roles_required("admin")
def report_action(report_id: int):
    row = query("SELECT * FROM reports WHERE id = ?", (report_id,), one=True)
    if row is None:
        abort(404)
    action = request.form.get("action") or ""
    if action not in {"resolved", "rejected"}:
        abort(400)
    execute(
        "UPDATE reports SET status = ?, resolved_at = ? WHERE id = ?",
        (action, utcnow(), report_id),
    )
    log_event("report.resolve", "report", report_id, {"status": action})
    flash("Жалоба обработана.", "success")
    return redirect(url_for("admin.reports"))


@bp.get("/users")
@login_required
@roles_required("admin")
def users():
    q = (request.args.get("q") or "").strip()[:120]
    role = request.args.get("role") or ""
    where, params = ["1 = 1"], []
    if q:
        like = like_pattern(q)
        where.append("(email LIKE ? ESCAPE '\\' OR nickname LIKE ? ESCAPE '\\' OR first_name LIKE ? ESCAPE '\\')")
        params += [like, like, like]
    if role in ROLES:
        where.append("role = ?")
        params.append(role)
    where_sql = " AND ".join(where)
    total = scalar(f"SELECT COUNT(*) FROM users WHERE {where_sql}", params)
    page = paginate(total, request.args.get("page"), current_app.config["ITEMS_PER_PAGE"])
    rows = query(
        f"SELECT * FROM users WHERE {where_sql} ORDER BY created_at DESC LIMIT ? OFFSET ?",
        [*params, page.limit, page.offset],
    )
    return render_template(
        "admin/users.html",
        users=rows,
        page_obj=page,
        q=q,
        role=role,
        roles=ROLES,
        total=total,
    )


@bp.post("/users/<int:user_id>/status")
@login_required
@roles_required("admin")
def user_status(user_id: int):
    row = query("SELECT * FROM users WHERE id = ?", (user_id,), one=True)
    if row is None:
        abort(404)
    if row["id"] == g.user["id"]:
        flash("Нельзя заблокировать собственный аккаунт.", "error")
        return redirect(url_for("admin.users"))
    action = request.form.get("action") or ""
    if action not in {"block", "unblock"}:
        abort(400)
    execute("UPDATE users SET is_active = ? WHERE id = ?", (0 if action == "block" else 1, user_id))
    log_event(f"user.{action}", "user", user_id)
    flash("Статус пользователя обновлён.", "success")
    return redirect(url_for("admin.users"))


@bp.post("/users/<int:user_id>/role")
@login_required
@roles_required("admin")
def user_role(user_id: int):
    row = query("SELECT * FROM users WHERE id = ?", (user_id,), one=True)
    if row is None:
        abort(404)
    role = request.form.get("role") or ""
    if role not in ROLES:
        abort(400)
    if row["id"] == g.user["id"] and role != "admin":
        flash("Нельзя снять права администратора с себя.", "error")
        return redirect(url_for("admin.users"))
    execute("UPDATE users SET role = ? WHERE id = ?", (role, user_id))
    log_event("user.role", "user", user_id, {"role": role})
    flash("Роль обновлена.", "success")
    return redirect(url_for("admin.users"))


@bp.get("/companies")
@login_required
@roles_required("admin")
def companies():
    q = (request.args.get("q") or "").strip()[:120]
    where, params = ["1 = 1"], []
    if q:
        like = f"%{q}%"
        where.append("(c.name LIKE ? OR c.inn LIKE ?)")
        params += [like, like]
    where_sql = " AND ".join(where)
    rows = query(
        f"""
        SELECT c.*, u.email AS owner_email,
               (SELECT COUNT(*) FROM vacancies v WHERE v.company_id = c.id) AS vacancies
          FROM companies c JOIN users u ON u.id = c.owner_id
         WHERE {where_sql} ORDER BY c.created_at DESC LIMIT 200
        """,
        params,
    )
    return render_template("admin/companies.html", companies=rows, q=q)


@bp.post("/companies/<int:company_id>/verify")
@login_required
@roles_required("admin")
def company_verify(company_id: int):
    row = query("SELECT * FROM companies WHERE id = ?", (company_id,), one=True)
    if row is None:
        abort(404)
    execute(
        "UPDATE companies SET is_verified = ?, updated_at = ? WHERE id = ?",
        (0 if row["is_verified"] else 1, utcnow(), company_id),
    )
    log_event("company.verify", "company", company_id, {"verified": not row["is_verified"]})
    flash("Статус проверки обновлён.", "success")
    return redirect(url_for("admin.companies"))


@bp.get("/vacancies")
@login_required
@roles_required("admin")
def vacancies():
    status = request.args.get("status") or ""
    where, params = ["1 = 1"], []
    if status in {"draft", "published", "archived"}:
        where.append("v.status = ?")
        params.append(status)
    rows = query(
        f"""
        SELECT v.*, c.name AS company_name
          FROM vacancies v JOIN companies c ON c.id = v.company_id
         WHERE {' AND '.join(where)}
         ORDER BY v.created_at DESC LIMIT 200
        """,
        params,
    )
    return render_template("admin/vacancies.html", vacancies=rows, status=status)


@bp.post("/vacancies/<int:vacancy_id>/status")
@login_required
@roles_required("admin")
def vacancy_status(vacancy_id: int):
    rate_limit("admin_vacancy", 60, 3600, by_user=True)
    status = request.form.get("status") or ""
    if status not in {"draft", "published", "archived"}:
        abort(400)
    execute(
        "UPDATE vacancies SET status = ?, updated_at = ? WHERE id = ?",
        (status, utcnow(), vacancy_id),
    )
    log_event("vacancy.moderate", "vacancy", vacancy_id, {"status": status})
    flash("Статус вакансии обновлён.", "success")
    return redirect(url_for("admin.vacancies"))


@bp.get("/audit")
@login_required
@roles_required("admin")
def audit():
    rows = query("SELECT * FROM audit_log ORDER BY created_at DESC LIMIT 200")
    return render_template("admin/audit.html", entries=rows)
