"""Оценка резюме: подбор вакансии и разбор соответствия."""
from __future__ import annotations

import json

from flask import (
    Blueprint,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    url_for,
)

from ..auth import is_admin, login_required
from ..db import insert, query, utcnow
from ..security import rate_limit
from ..services import assessment
from ..utils import parse_int

bp = Blueprint("assessment", __name__, url_prefix="/assessment")


@bp.get("")
@login_required
def index():
    if g.user["role"] in {"employer", "university"}:
        return redirect(url_for("employer.dashboard"))
    resume = query("SELECT * FROM resumes WHERE user_id = ?", (g.user["id"],), one=True)
    vacancies = query(
        """
        SELECT v.id, v.title, v.city, v.employment, c.name AS company_name
          FROM vacancies v JOIN companies c ON c.id = v.company_id
         WHERE v.status = 'published'
         ORDER BY COALESCE(v.published_at, v.created_at) DESC LIMIT 50
        """
    )
    history = query(
        "SELECT * FROM assessments WHERE user_id = ? ORDER BY created_at DESC LIMIT 10",
        (g.user["id"],),
    )
    return render_template(
        "assessment/index.html",
        resume=resume,
        vacancies=vacancies,
        history=history,
        provider=assessment.provider_name(),
    )


@bp.post("")
@login_required
def run():
    rate_limit("assessment", 30, 3600, by_user=True)
    if g.user["role"] != "student":
        abort(403)
    vacancy_id = parse_int(request.form.get("vacancy_id"))
    if not vacancy_id:
        flash("Выберите вакансию.", "warning")
        return redirect(url_for("assessment.index"))
    vacancy = query(
        """
        SELECT v.*, c.name AS company_name, c.is_verified AS company_verified
          FROM vacancies v JOIN companies c ON c.id = v.company_id
         WHERE v.id = ? AND v.status = 'published'
        """,
        (vacancy_id,),
        one=True,
    )
    if vacancy is None:
        abort(404)
    resume = query("SELECT * FROM resumes WHERE user_id = ?", (g.user["id"],), one=True)
    if resume is None:
        flash("Сначала заполните резюме.", "warning")
        return redirect(url_for("profiles.resume", next=url_for("assessment.index")))

    cover_letter = (request.form.get("cover_letter") or "").strip()[:3000]
    result = assessment.evaluate(g.user, vacancy, resume, cover_letter)
    assessment_id = insert(
        "assessments",
        {
            "user_id": g.user["id"],
            "vacancy_id": vacancy_id,
            "provider": result.provider,
            "score": result.score,
            "verdict": result.verdict,
            "summary": result.summary,
            "rubric_json": json.dumps(result.rubric, ensure_ascii=False),
            "strengths_json": json.dumps(result.strengths, ensure_ascii=False),
            "gaps_json": json.dumps(result.gaps, ensure_ascii=False),
            "created_at": utcnow(),
        },
    )
    return redirect(url_for("assessment.result", assessment_id=assessment_id))


@bp.get("/<int:assessment_id>")
@login_required
def result(assessment_id: int):
    row = query("SELECT * FROM assessments WHERE id = ?", (assessment_id,), one=True)
    if row is None:
        abort(404)
    if row["user_id"] != g.user["id"] and not is_admin():
        abort(403)
    vacancy = None
    if row["vacancy_id"]:
        vacancy = query(
            "SELECT v.*, c.name AS company_name FROM vacancies v "
            "JOIN companies c ON c.id = v.company_id WHERE v.id = ?",
            (row["vacancy_id"],),
            one=True,
        )
    return render_template(
        "assessment/result.html",
        result=row,
        vacancy=vacancy,
        rubric=json.loads(row["rubric_json"] or "{}"),
        strengths=json.loads(row["strengths_json"] or "[]"),
        gaps=json.loads(row["gaps_json"] or "[]"),
        weights=assessment.WEIGHTS,
    )
