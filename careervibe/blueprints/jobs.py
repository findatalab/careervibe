"""Вакансии и стажировки: лента, карточка, публикация, отклики."""
from __future__ import annotations

import json

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from ..auth import company_for, current_user, is_admin, login_required, roles_required
from ..db import execute, insert, query, scalar, utcnow
from ..domain import APPLICATION_STATUSES, EMPLOYMENT, WORK_MODES
from ..security import rate_limit, safe_next
from ..services import assessment, notifications, plans
from ..services.audit import log_event
from ..utils import like_pattern, paginate, parse_int

bp = Blueprint("jobs", __name__)


# ---------------------------------------------------------------------------
# Выборки
# ---------------------------------------------------------------------------
VACANCY_SELECT = """
SELECT v.*, c.name AS company_name, c.slug AS company_slug, c.kind AS company_kind,
       c.is_verified AS company_verified, c.logo AS company_logo, c.city AS company_city,
       c.owner_id AS company_owner_id, u.nickname AS author_nickname
  FROM vacancies v
  JOIN companies c ON c.id = v.company_id
  JOIN users u ON u.id = v.author_id
"""


def _vacancy(vacancy_id: int):
    return query(VACANCY_SELECT + " WHERE v.id = ?", (vacancy_id,), one=True)


def _get_vacancy(vacancy_id: int):
    vacancy = _vacancy(vacancy_id)
    if vacancy is None:
        abort(404)
    if vacancy["status"] != "published":
        user = current_user()
        allowed = user and (user["role"] == "admin" or vacancy["company_owner_id"] == user["id"])
        if not allowed:
            abort(404)
    return vacancy


def _require_company():
    user = current_user()
    company = company_for(user) if user else None
    if company is None:
        flash("Сначала заполните профиль компании.", "warning")
        return None
    return company


def _can_edit(vacancy) -> bool:
    user = current_user()
    return bool(user) and (user["role"] == "admin" or vacancy["company_owner_id"] == user["id"])


def _back(fallback: str) -> str:
    return safe_next(request.form.get("next") or request.referrer, fallback)


# ---------------------------------------------------------------------------
# Лента
# ---------------------------------------------------------------------------
@bp.get("/jobs")
def index():
    q = (request.args.get("q") or "").strip()[:120]
    employment = request.args.get("employment") or ""
    work_mode = request.args.get("work_mode") or ""
    city = (request.args.get("city") or "").strip()[:80]
    salary_from = parse_int(request.args.get("salary_from"))
    sort = request.args.get("sort") or "new"

    where = ["v.status = 'published'"]
    params: list = []
    if q:
        where.append("(v.title LIKE ? ESCAPE '\\' OR v.skills LIKE ? ESCAPE '\\' OR c.name LIKE ? ESCAPE '\\')")
        like = like_pattern(q)
        params += [like, like, like]
    if employment in EMPLOYMENT:
        where.append("v.employment = ?")
        params.append(employment)
    if work_mode in WORK_MODES:
        where.append("v.work_mode = ?")
        params.append(work_mode)
    if city:
        where.append("v.city = ?")
        params.append(city)
    if salary_from:
        where.append("COALESCE(v.salary_to, v.salary_from, 0) >= ?")
        params.append(salary_from)

    where_sql = " AND ".join(where)
    total = scalar(f"SELECT COUNT(*) FROM vacancies v JOIN companies c ON c.id = v.company_id WHERE {where_sql}", params)
    page = paginate(total, request.args.get("page"), current_app.config["ITEMS_PER_PAGE"])

    order = "(v.boosted_until IS NOT NULL AND v.boosted_until > ?) DESC, "
    boost_params = [utcnow()]
    if sort == "salary":
        order += "COALESCE(v.salary_from, 0) DESC, v.created_at DESC"
    else:
        order += "COALESCE(v.published_at, v.created_at) DESC"

    vacancies = query(
        VACANCY_SELECT + f" WHERE {where_sql} ORDER BY {order} LIMIT ? OFFSET ?",
        [*boost_params, *params, page.limit, page.offset],
    )
    cities = [
        r["city"]
        for r in query(
            "SELECT DISTINCT city FROM vacancies WHERE status = 'published' AND city <> '' ORDER BY city"
        )
    ]
    return render_template(
        "jobs/index.html",
        vacancies=vacancies,
        page_obj=page,
        cities=cities,
        filters={
            "q": q,
            "employment": employment,
            "work_mode": work_mode,
            "city": city,
            "salary_from": salary_from,
            "sort": sort,
        },
        total=total,
    )


@bp.get("/jobs/<int:vacancy_id>")
def detail(vacancy_id: int):
    vacancy = _get_vacancy(vacancy_id)
    user = current_user()

    viewed = session.get("viewed_vacancies", [])
    if vacancy_id not in viewed:
        execute("UPDATE vacancies SET views = views + 1 WHERE id = ?", (vacancy_id,))
        viewed.append(vacancy_id)
        session["viewed_vacancies"] = viewed[-80:]

    my_application = None
    can_apply = False
    resume = None
    is_saved = False
    if user:
        is_saved = bool(
            query(
                "SELECT 1 FROM saved_vacancies WHERE user_id = ? AND vacancy_id = ?",
                (user["id"], vacancy_id),
                one=True,
            )
        )
    if user and user["role"] == "student":
        my_application = query(
            "SELECT * FROM applications WHERE vacancy_id = ? AND user_id = ?",
            (vacancy_id, user["id"]),
            one=True,
        )
        resume = query("SELECT * FROM resumes WHERE user_id = ?", (user["id"],), one=True)
        can_apply = (
            my_application is None
            and vacancy["status"] == "published"
            and vacancy["company_owner_id"] != user["id"]
        )

    quiz = _quiz_view(
        query("SELECT * FROM quiz_questions WHERE vacancy_id = ? ORDER BY position, id", (vacancy_id,))
    )
    related = query(
        VACANCY_SELECT
        + " WHERE v.status = 'published' AND v.id <> ? AND (v.company_id = ? OR v.employment = ?)"
        + " ORDER BY COALESCE(v.published_at, v.created_at) DESC LIMIT 3",
        (vacancy_id, vacancy["company_id"], vacancy["employment"]),
    )
    applications_count = (
        scalar("SELECT COUNT(*) FROM applications WHERE vacancy_id = ?", (vacancy_id,))
        if _can_edit(vacancy)
        else None
    )
    return render_template(
        "jobs/detail.html",
        vacancy=vacancy,
        quiz=quiz,
        related=related,
        my_application=my_application,
        can_apply=can_apply,
        resume=resume,
        applications_count=applications_count,
        is_saved=is_saved,
    )


# ---------------------------------------------------------------------------
# Публикация
# ---------------------------------------------------------------------------
@bp.route("/jobs/new", methods=["GET", "POST"])
@login_required
@roles_required("employer", "university", "admin")
def create():
    company = _require_company()
    if company is None:
        return redirect(url_for("employer.company_edit"))
    if not plans.can_publish(company):
        flash(
            f"На тарифе «{plans.plan_of(company)['name']}» доступно "
            f"{plans.plan_of(company)['vacancies']} активных вакансий. Повысьте тариф, чтобы добавить ещё.",
            "warning",
        )
        return redirect(url_for("employer.billing"))

    if request.method == "POST":
        data, errors = _read_form()
        if errors:
            return render_template(
                "jobs/form.html",
                vacancy=None,
                data=data,
                errors=errors,
                company=company,
                quiz=data.get("_quiz") or [],
            )
        status = "published" if request.form.get("publish") else "draft"
        if status == "published" and not plans.can_publish(company):
            status = "draft"
            flash("Лимит активных вакансий исчерпан, сохранено как черновик.", "warning")
        quiz = data.pop("_quiz", [])
        now = utcnow()
        vacancy_id = insert(
            "vacancies",
            {
                **data,
                "company_id": company["id"],
                "author_id": g.user["id"],
                "status": status,
                "published_at": now if status == "published" else None,
                "created_at": now,
                "updated_at": now,
            },
        )
        _save_quiz(vacancy_id, quiz)
        log_event("vacancy.create", "vacancy", vacancy_id, {"status": status})
        flash("Вакансия опубликована." if status == "published" else "Черновик сохранён.", "success")
        return redirect(url_for("jobs.detail", vacancy_id=vacancy_id))

    return render_template("jobs/form.html", vacancy=None, data={}, errors={}, company=company, quiz=[])


@bp.route("/jobs/<int:vacancy_id>/edit", methods=["GET", "POST"])
@login_required
def edit(vacancy_id: int):
    vacancy = _vacancy(vacancy_id)
    if vacancy is None:
        abort(404)
    if not _can_edit(vacancy):
        abort(403)
    company = company_for(current_user())
    quiz = _quiz_view(
        query("SELECT * FROM quiz_questions WHERE vacancy_id = ? ORDER BY position, id", (vacancy_id,))
    )
    has_applications = scalar("SELECT COUNT(*) FROM applications WHERE vacancy_id = ?", (vacancy_id,))

    if request.method == "POST":
        data, errors = _read_form()
        if errors:
            return render_template(
                "jobs/form.html",
                vacancy=vacancy,
                data=data,
                errors=errors,
                company=company,
                quiz=data.get("_quiz") or quiz,
            )
        quiz_data = data.pop("_quiz", [])
        if request.form.get("publish") and vacancy["status"] != "published":
            if not plans.can_publish(company):
                flash("Лимит активных вакансий исчерпан. Повысьте тариф или архивируйте другую вакансию.", "warning")
                return render_template(
                    "jobs/form.html",
                    vacancy=vacancy,
                    data=data,
                    errors=errors,
                    company=company,
                    quiz=data.get("_quiz") or quiz,
                )
            data["status"] = "published"
            data["published_at"] = vacancy["published_at"] or utcnow()
        elif request.form.get("archive"):
            data["status"] = "archived"
        data["updated_at"] = utcnow()

        assignments = ", ".join(f"{key} = ?" for key in data)
        execute(
            f"UPDATE vacancies SET {assignments} WHERE id = ?",
            [*data.values(), vacancy_id],
        )
        if not has_applications:
            execute("DELETE FROM quiz_questions WHERE vacancy_id = ?", (vacancy_id,))
            _save_quiz(vacancy_id, quiz_data)
        log_event("vacancy.update", "vacancy", vacancy_id)
        flash("Изменения сохранены.", "success")
        return redirect(url_for("jobs.detail", vacancy_id=vacancy_id))

    data = dict(vacancy)
    return render_template(
        "jobs/form.html", vacancy=vacancy, data=data, errors={}, company=company, quiz=quiz
    )


@bp.post("/jobs/<int:vacancy_id>/status")
@login_required
def set_status(vacancy_id: int):
    vacancy = _vacancy(vacancy_id)
    if vacancy is None:
        abort(404)
    if not _can_edit(vacancy):
        abort(403)
    status = request.form.get("status") or ""
    if status not in {"published", "archived", "draft"}:
        abort(400)
    if status == "published":
        company = company_for(current_user())
        if company is None or not plans.can_publish(company, exclude=vacancy_id):
            flash("Лимит активных вакансий исчерпан.", "warning")
            return redirect(url_for("employer.vacancies"))
    execute(
        "UPDATE vacancies SET status = ?, published_at = COALESCE(published_at, ?), updated_at = ? WHERE id = ?",
        (status, utcnow() if status == "published" else None, utcnow(), vacancy_id),
    )
    log_event("vacancy.status", "vacancy", vacancy_id, {"status": status})
    flash("Статус вакансии обновлён.", "success")
    return redirect(_back(url_for("employer.vacancies")))


@bp.post("/jobs/<int:vacancy_id>/delete")
@login_required
def delete(vacancy_id: int):
    vacancy = _vacancy(vacancy_id)
    if vacancy is None:
        abort(404)
    if not _can_edit(vacancy):
        abort(403)
    execute("DELETE FROM vacancies WHERE id = ?", (vacancy_id,))
    log_event("vacancy.delete", "vacancy", vacancy_id, {"title": vacancy["title"]})
    flash("Вакансия удалена.", "success")
    return redirect(url_for("employer.vacancies"))


# ---------------------------------------------------------------------------
# Отклики соискателя
# ---------------------------------------------------------------------------
@bp.post("/jobs/<int:vacancy_id>/apply")
@login_required
def apply(vacancy_id: int):
    vacancy = _get_vacancy(vacancy_id)
    user = g.user
    if user["role"] != "student":
        abort(403)
    if vacancy["company_owner_id"] == user["id"]:
        abort(403)
    if vacancy["status"] != "published":
        abort(404)

    existing = query(
        "SELECT id FROM applications WHERE vacancy_id = ? AND user_id = ?",
        (vacancy_id, user["id"]),
        one=True,
    )
    if existing:
        flash("Вы уже откликнулись на эту вакансию.", "info")
        return redirect(url_for("jobs.detail", vacancy_id=vacancy_id))

    resume = query("SELECT * FROM resumes WHERE user_id = ?", (user["id"],), one=True)
    if resume is None or not ((resume["summary"] or "").strip() or (resume["skills"] or "").strip()):
        flash("Заполните резюме — без него работодатель не увидит ваш профиль.", "warning")
        return redirect(url_for("profiles.resume", next=url_for("jobs.detail", vacancy_id=vacancy_id)))

    cover_letter = (request.form.get("cover_letter") or "").strip()
    if len(cover_letter) > 3000:
        flash("Сопроводительное письмо длиннее 3000 символов.", "error")
        return redirect(url_for("jobs.detail", vacancy_id=vacancy_id))

    quiz = query("SELECT * FROM quiz_questions WHERE vacancy_id = ? ORDER BY position, id", (vacancy_id,))
    quiz_score = 0
    answers: list[tuple[int, int | None, int]] = []
    for question in quiz:
        raw = request.form.get(f"answer_{question['id']}")
        choice = parse_int(raw, None)
        correct = 1 if choice is not None and choice == question["correct_index"] else 0
        quiz_score += correct
        answers.append((question["id"], choice, correct))

    result = assessment.evaluate(user, vacancy, resume, cover_letter)
    snapshot = json.dumps(
        {
            "title": resume["title"],
            "summary": resume["summary"],
            "experience": resume["experience"],
            "education": resume["education"],
            "skills": resume["skills"],
        },
        ensure_ascii=False,
    )
    application_id = insert(
        "applications",
        {
            "vacancy_id": vacancy_id,
            "user_id": user["id"],
            "status": "new",
            "cover_letter": cover_letter,
            "resume_snapshot": snapshot,
            "match_score": result.score,
            "match_summary": result.summary,
            "quiz_score": quiz_score,
            "quiz_total": len(quiz),
            "created_at": utcnow(),
            "updated_at": utcnow(),
        },
    )
    for question_id, choice, correct in answers:
        insert(
            "quiz_answers",
            {
                "application_id": application_id,
                "question_id": question_id,
                "selected_index": choice,
                "is_correct": correct,
            },
        )
    insert(
        "assessments",
        {
            "user_id": user["id"],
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
    log_event("application.create", "application", application_id, {"vacancy_id": vacancy_id})
    notifications.notify(
        vacancy["company_owner_id"],
        f"Новый отклик на «{vacancy['title']}»",
        body=f"{g.user['first_name'] or g.user['nickname']} откликнулся на вакансию. "
        f"Оценка соответствия: {result.score} из 100.",
        url=url_for("jobs.vacancy_applications", vacancy_id=vacancy_id),
        kind="application",
    )
    flash("Отклик отправлен. Статус смотрите в разделе «Мои отклики».", "success")
    return redirect(url_for("jobs.my_applications"))


@bp.get("/applications")
@login_required
def my_applications():
    rows = query(
        """
        SELECT a.*, v.title, v.city, v.employment, v.work_mode, v.id AS vacancy_id,
               c.id AS company_id, c.name AS company_name, c.logo AS company_logo, c.is_verified
          FROM applications a
          JOIN vacancies v ON v.id = a.vacancy_id
          JOIN companies c ON c.id = v.company_id
         WHERE a.user_id = ?
         ORDER BY a.created_at DESC
        """,
        (g.user["id"],),
    )
    return render_template("jobs/applications.html", applications=rows)


@bp.post("/applications/<int:application_id>/withdraw")
@login_required
def withdraw(application_id: int):
    row = query("SELECT * FROM applications WHERE id = ?", (application_id,), one=True)
    if row is None:
        abort(404)
    if row["user_id"] != g.user["id"]:
        abort(403)
    execute("DELETE FROM applications WHERE id = ?", (application_id,))
    log_event("application.withdraw", "application", application_id)
    flash("Отклик отозван.", "success")
    return redirect(url_for("jobs.my_applications"))


# ---------------------------------------------------------------------------
# Работа с формой
# ---------------------------------------------------------------------------
def _read_form():
    form = request.form
    data = {
        "title": (form.get("title") or "").strip()[:120],
        "description": (form.get("description") or "").strip()[:8000],
        "requirements": (form.get("requirements") or "").strip()[:4000],
        "responsibilities": (form.get("responsibilities") or "").strip()[:4000],
        "skills": (form.get("skills") or "").strip()[:600],
        "city": (form.get("city") or "").strip()[:80],
        "work_mode": form.get("work_mode") or "office",
        "employment": form.get("employment") or "internship",
        "salary_from": parse_int(form.get("salary_from")),
        "salary_to": parse_int(form.get("salary_to")),
        "currency": "RUB",
    }
    errors: dict[str, str] = {}
    if len(data["title"]) < 3:
        errors["title"] = "Укажите название вакансии."
    if len(data["description"]) < 50:
        errors["description"] = "Опишите задачи и условия — не меньше 50 символов."
    if data["work_mode"] not in WORK_MODES:
        errors["work_mode"] = "Выберите формат работы."
    if data["employment"] not in EMPLOYMENT:
        errors["employment"] = "Выберите тип занятости."
    if data["salary_from"] and data["salary_to"] and data["salary_from"] > data["salary_to"]:
        errors["salary_to"] = "Верхняя граница меньше нижней."
    for key in ("salary_from", "salary_to"):
        if data[key] is not None and not 0 <= data[key] <= 10_000_000:
            errors[key] = "Недопустимая сумма."
    try:
        questions = _parse_quiz(form)
    except ValueError as exc:
        errors["quiz"] = str(exc)
        questions = []
    data["_quiz"] = questions
    return data, errors


def _parse_quiz(form) -> list[dict]:
    questions: list[dict] = []
    for index in range(1, 4):
        text = (form.get(f"quiz_{index}_text") or "").strip()
        if not text:
            continue
        options = [(form.get(f"quiz_{index}_option_{slot}") or "").strip() for slot in range(1, 5)]
        options = [option[:160] for option in options if option]
        if len(options) < 2:
            raise ValueError(f"Вопрос {index}: нужно минимум два варианта ответа.")
        correct = parse_int(form.get(f"quiz_{index}_correct"), 0) or 0
        if correct >= len(options):
            correct = 0
        questions.append(
            {"text": text[:300], "options": options, "correct": correct, "position": index}
        )
    return questions


def _quiz_view(rows) -> list[dict]:
    """Превращает строки БД в структуру для шаблона: варианты уже разобраны."""
    result = []
    for row in rows:
        try:
            options = json.loads(row["options_json"] or "[]")
        except (ValueError, TypeError):
            options = []
        if not isinstance(options, list):
            options = []
        result.append(
            {
                "id": row["id"],
                "text": row["text"],
                "options": [str(item) for item in options],
                "correct": int(row["correct_index"] or 0),
                "position": row["position"],
            }
        )
    return result


def _save_quiz(vacancy_id: int, questions: list[dict]) -> None:
    for question in questions:
        insert(
            "quiz_questions",
            {
                "vacancy_id": vacancy_id,
                "text": question["text"],
                "options_json": json.dumps(question["options"], ensure_ascii=False),
                "correct_index": question["correct"],
                "position": question["position"],
                "created_at": utcnow(),
            },
        )


@bp.get("/jobs/<int:vacancy_id>/applications")
@login_required
def vacancy_applications(vacancy_id: int):
    vacancy = _vacancy(vacancy_id)
    if vacancy is None:
        abort(404)
    if not _can_edit(vacancy):
        abort(403)
    rows = query(
        """
        SELECT a.*, u.nickname, u.first_name, u.last_name, u.university, u.faculty,
               u.city, u.graduation_year, u.avatar, u.id AS user_id
          FROM applications a
          JOIN users u ON u.id = a.user_id
         WHERE a.vacancy_id = ?
         ORDER BY a.match_score DESC, a.created_at DESC
        """,
        (vacancy_id,),
    )
    return render_template(
        "jobs/applications_list.html",
        vacancy=vacancy,
        applications=rows,
        statuses=APPLICATION_STATUSES,
    )


@bp.post("/applications/<int:application_id>/status")
@login_required
def application_status(application_id: int):
    row = query(
        """
        SELECT a.*, v.company_id, c.owner_id, v.id AS vacancy_id
          FROM applications a
          JOIN vacancies v ON v.id = a.vacancy_id
          JOIN companies c ON c.id = v.company_id
         WHERE a.id = ?
        """,
        (application_id,),
        one=True,
    )
    if row is None:
        abort(404)
    if row["owner_id"] != g.user["id"] and not is_admin():
        abort(403)
    status = request.form.get("status") or ""
    if status not in APPLICATION_STATUSES:
        abort(400)
    execute(
        "UPDATE applications SET status = ?, updated_at = ? WHERE id = ?",
        (status, utcnow(), application_id),
    )
    log_event("application.status", "application", application_id, {"status": status})
    if status != "new" and row["user_id"]:
        label = APPLICATION_STATUSES.get(status, status)
        notifications.notify(
            row["user_id"],
            f"Статус отклика: {label}",
            body=f"Работодатель обновил статус вашего отклика №{application_id}.",
            url=url_for("jobs.my_applications"),
            kind="application",
        )
    flash("Статус отклика обновлён.", "success")
    return redirect(url_for("jobs.vacancy_applications", vacancy_id=row["vacancy_id"]))


# ---------------------------------------------------------------------------
# Закладки вакансий
# ---------------------------------------------------------------------------
@bp.post("/jobs/<int:vacancy_id>/save")
@login_required
def toggle_saved(vacancy_id: int):
    rate_limit("save", 120, 3600, by_user=True)
    vacancy = _get_vacancy(vacancy_id)
    saved = query(
        "SELECT 1 FROM saved_vacancies WHERE user_id = ? AND vacancy_id = ?",
        (g.user["id"], vacancy_id),
        one=True,
    )
    if saved:
        execute(
            "DELETE FROM saved_vacancies WHERE user_id = ? AND vacancy_id = ?",
            (g.user["id"], vacancy_id),
        )
        flash("Вакансия убрана из закладок.", "info")
    else:
        insert(
            "saved_vacancies",
            {"user_id": g.user["id"], "vacancy_id": vacancy_id, "created_at": utcnow()},
        )
        flash(f"Вакансия «{vacancy['title']}» в закладках.", "success")
    return redirect(_back(url_for("jobs.detail", vacancy_id=vacancy_id)))


@bp.get("/saved")
@login_required
def saved():
    rows = query(
        VACANCY_SELECT
        + """
          JOIN saved_vacancies s ON s.vacancy_id = v.id
         WHERE s.user_id = ?
         ORDER BY s.created_at DESC
        """,
        (g.user["id"],),
    )
    return render_template("jobs/saved.html", vacancies=rows)
