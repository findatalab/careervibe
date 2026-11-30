"""Публичные страницы: главная, компании, статические разделы, файлы."""
from __future__ import annotations

import re

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    send_from_directory,
    url_for,
)

from ..auth import current_user, login_required
from ..db import insert, query, scalar, utcnow
from ..security import rate_limit, safe_next, upload_headers
from ..utils import paginate

bp = Blueprint("public", __name__)

_STORED_NAME = re.compile(r"^[a-f0-9]{32}\.(png|jpg|jpeg|gif|webp|pdf|txt|md|zip)$")

REPORT_REASONS = {
    "spam": "Спам или реклама",
    "abuse": "Оскорбления и агрессия",
    "fraud": "Мошенничество",
    "wrong": "Не относится к теме",
    "other": "Другое",
}


@bp.get("/")
def home():
    stats = {
        "students": scalar("SELECT COUNT(*) FROM users WHERE role = 'student' AND is_active = 1"),
        "vacancies": scalar("SELECT COUNT(*) FROM vacancies WHERE status = 'published'"),
        "companies": scalar("SELECT COUNT(*) FROM companies WHERE is_verified = 1"),
        "questions": scalar("SELECT COUNT(*) FROM questions"),
    }
    vacancies = query(
        """
        SELECT v.*, c.name AS company_name, c.logo AS company_logo, c.is_verified
        FROM vacancies v JOIN companies c ON c.id = v.company_id
        WHERE v.status = 'published'
        ORDER BY CASE WHEN v.boosted_until IS NOT NULL AND v.boosted_until > ? THEN 0 ELSE 1 END,
                 v.published_at DESC
        LIMIT 4
        """,
        (utcnow(),),
    )
    questions = query(
        """
        SELECT q.*, u.nickname, u.first_name, u.last_name, u.avatar,
               (SELECT COUNT(*) FROM answers a WHERE a.question_id = q.id) AS answers_count
        FROM questions q JOIN users u ON u.id = q.user_id
        ORDER BY q.created_at DESC LIMIT 5
        """
    )
    tags = query(
        """
        SELECT t.name, COUNT(qt.question_id) AS total
        FROM tags t JOIN question_tags qt ON qt.tag_id = t.id
        GROUP BY t.id ORDER BY total DESC, t.name LIMIT 10
        """
    )
    companies = query(
        """
        SELECT c.*, (SELECT COUNT(*) FROM vacancies v WHERE v.company_id = c.id AND v.status='published') AS vacancy_count
        FROM companies c
        WHERE c.is_verified = 1
        ORDER BY vacancy_count DESC, c.name LIMIT 6
        """
    )
    return render_template(
        "public/home.html",
        stats=stats,
        vacancies=vacancies,
        questions=questions,
        tags=tags,
        companies=companies,
    )


@bp.get("/companies")
def companies():
    q = (request.args.get("q") or "").strip()
    page = request.args.get("page", 1)
    where = ["c.is_verified = 1"]
    args: list = []
    if q:
        where.append("(c.name LIKE ? ESCAPE '\\' OR c.industry LIKE ? ESCAPE '\\')")
        needle = f"%{_escape_like(q)}%"
        args += [needle, needle]
    clause = " AND ".join(where)
    total = scalar(f"SELECT COUNT(*) FROM companies c WHERE {clause}", args)
    pagination = paginate(total, page, 12)
    rows = query(
        f"""
        SELECT c.*, (SELECT COUNT(*) FROM vacancies v WHERE v.company_id = c.id AND v.status='published') AS vacancy_count
        FROM companies c WHERE {clause}
        ORDER BY vacancy_count DESC, c.name
        LIMIT ? OFFSET ?
        """,
        args + [pagination.per_page, pagination.offset],
    )
    return render_template("public/companies.html", companies=rows, pagination=pagination, q=q)


@bp.get("/companies/<int:company_id>")
def company(company_id: int):
    company_row = query("SELECT * FROM companies WHERE id = ?", (company_id,), one=True)
    if company_row is None:
        abort(404)
    vacancies = query(
        """
        SELECT * FROM vacancies WHERE company_id = ? AND status = 'published'
        ORDER BY published_at DESC LIMIT 20
        """,
        (company_id,),
    )
    return render_template("public/company.html", company=company_row, vacancies=vacancies)


@bp.get("/uploads/<name>")
def uploaded_file(name: str):
    if not _STORED_NAME.match(name):
        abort(404)
    directory = current_app.config["UPLOAD_DIR"]
    response = send_from_directory(directory, name, max_age=31536000, conditional=True)
    row = query("SELECT mime FROM attachments WHERE stored_name = ?", (name,), one=True)
    mime = row["mime"] if row else "application/octet-stream"
    return upload_headers(response, mime=mime)


@bp.post("/report")
@login_required
def report():
    rate_limit("report", 10, 3600, by_user=True)
    entity_type = request.form.get("entity_type", "")
    entity_id = request.form.get("entity_id", type=int)
    reason = request.form.get("reason", "")
    comment = (request.form.get("comment") or "").strip()[:800]
    if entity_type not in {"question", "answer", "vacancy", "user"} or not entity_id:
        abort(400)
    if reason not in REPORT_REASONS:
        abort(400)
    exists = query(
        "SELECT 1 FROM reports WHERE reporter_id = ? AND entity_type = ? AND entity_id = ? AND status = 'open'",
        (current_user()["id"], entity_type, entity_id),
        one=True,
    )
    if exists:
        flash("Жалоба уже отправлена. Модератор её рассматривает.", "info")
    else:
        insert(
            "reports",
            {
                "reporter_id": current_user()["id"],
                "entity_type": entity_type,
                "entity_id": entity_id,
                "reason": REPORT_REASONS[reason],
                "comment": comment,
                "created_at": utcnow(),
            },
        )
        flash("Спасибо, жалоба отправлена модератору.", "success")
    return redirect(safe_next(request.referrer, url_for("public.home")))


@bp.get("/robots.txt")
def robots():
    body = (
        "User-agent: *\n"
        "Disallow: /admin\n"
        "Disallow: /settings\n"
        "Disallow: /talent\n"
        "Disallow: /dashboard\n"
        f"Sitemap: {current_app.config['SITE_URL'].rstrip('/')}/sitemap.xml\n"
    )
    return current_app.response_class(body, mimetype="text/plain")


@bp.get("/.well-known/security.txt")
def security_txt():
    contact = current_app.config["CONTACT_EMAIL"]
    expires = "2027-12-31T23:59:59Z"
    body = (
        f"Contact: mailto:{contact}\n"
        "Preferred-Languages: ru, en\n"
        f"Canonical: {current_app.config['SITE_URL'].rstrip('/')}/.well-known/security.txt\n"
        f"Expires: {expires}\n"
    )
    return current_app.response_class(body, mimetype="text/plain")


@bp.get("/sitemap.xml")
def sitemap():
    base = current_app.config["SITE_URL"].rstrip("/")
    urls = [f"{base}{url_for('public.home')}", f"{base}{url_for('public.companies')}"]
    urls += [f"{base}{url_for('jobs.index')}", f"{base}{url_for('community.index')}"]
    for row in query("SELECT id FROM vacancies WHERE status = 'published' ORDER BY id DESC LIMIT 900"):
        urls.append(f"{base}{url_for('jobs.detail', vacancy_id=row['id'])}")
    for row in query("SELECT id FROM questions ORDER BY id DESC LIMIT 900"):
        urls.append(f"{base}{url_for('community.question_detail', question_id=row['id'])}")
    items = "".join(f"<url><loc>{u}</loc></url>" for u in urls)
    xml = f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{items}</urlset>'
    return current_app.response_class(xml, mimetype="application/xml")


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# ---------------------------------------------------------------------------
# Статические разделы
# ---------------------------------------------------------------------------
@bp.get("/about")
def about():
    return render_template("pages/about.html")


@bp.get("/rules")
def rules():
    return render_template("pages/rules.html")


@bp.get("/help")
def help_page():
    return render_template("pages/help.html", reasons=REPORT_REASONS)


@bp.get("/contacts")
def contacts():
    return render_template("pages/contacts.html")


@bp.get("/privacy")
def privacy():
    return render_template("pages/privacy.html")
