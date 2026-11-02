"""Вакансии, отклики, оценка и тарифы."""
from __future__ import annotations

import json

from conftest import login, make_company, make_user, make_vacancy


def _employer(app, plan="start"):
    owner = make_user(app, email="hr@example.com", nickname="hr", role="employer")
    company = make_company(app, owner, plan=plan)
    return owner, company


def test_employer_can_create_and_publish_vacancy(app, client):
    _employer(app)
    login(client, "hr@example.com")
    response = client.post(
        "/jobs/new",
        data={
            "title": "Стажёр-разработчик",
            "description": "Пишем внутренние сервисы на Python, работаем с наставником и код-ревью. "
            "Стажировка на 6 месяцев с возможностью перейти в штат.",
            "responsibilities": "Разработка небольших сервисов, тесты, обзоры кода.",
            "requirements": "Python, SQL, базовое понимание веба.",
            "skills": "python, sql, git",
            "employment": "internship",
            "work_mode": "hybrid",
            "city": "Москва",
            "salary_from": "50000",
            "salary_to": "70000",
            "publish": "1",
        },
    )
    assert response.status_code == 302
    page = client.get(response.headers["Location"])
    assert page.status_code == 200
    assert "Стажёр-разработчик".encode() in page.data
    assert "7".encode() in page.data or "70".encode() in page.data


def test_student_cannot_open_vacancy_form(app, client):
    make_user(app, email="student@example.com", nickname="student")
    login(client, "student@example.com")
    assert client.get("/jobs/new").status_code == 403


def test_apply_creates_application_with_match(app, client):
    owner, company = _employer(app)
    vacancy = make_vacancy(app, company, owner)
    student = make_user(app, email="student@example.com", nickname="student", skills="sql, excel")
    with app.app_context():
        from careervibe.db import insert, utcnow

        insert(
            "resumes",
            {
                "user_id": student,
                "title": "Аналитик данных",
                "summary": "Студент третьего курса, люблю данные и отчётность. Готовлюсь к стажировке.",
                "skills": "sql, excel, python",
                "created_at": utcnow(),
                "updated_at": utcnow(),
            },
        )
    login(client, "student@example.com")
    response = client.post(f"/jobs/{vacancy}/apply", data={"cover_letter": "Хочу к вам на стажировку"})
    assert response.status_code == 302

    with app.app_context():
        from careervibe.db import query

        row = query("SELECT * FROM applications WHERE vacancy_id = ?", (vacancy,), one=True)
        assert row is not None
        assert row["match_score"] > 0
        assert json.loads(row["resume_snapshot"])["title"] == "Аналитик данных"

    page = client.get("/applications")
    assert page.status_code == 200
    assert "Стажёр-аналитик".encode() in page.data


def test_cannot_apply_twice(app, client):
    owner, company = _employer(app)
    vacancy = make_vacancy(app, company, owner)
    student = make_user(app, email="student@example.com", nickname="student")
    with app.app_context():
        from careervibe.db import insert, utcnow

        insert(
            "resumes",
            {
                "user_id": student,
                "title": "Аналитик",
                "summary": "Короткое описание опыта и целей на стажировку в аналитике.",
                "created_at": utcnow(),
                "updated_at": utcnow(),
            },
        )
    login(client, "student@example.com")
    client.post(f"/jobs/{vacancy}/apply", data={"cover_letter": "Первый"})
    client.post(f"/jobs/{vacancy}/apply", data={"cover_letter": "Второй"})
    with app.app_context():
        from careervibe.db import scalar

        assert scalar("SELECT COUNT(*) FROM applications WHERE vacancy_id = ?", (vacancy,)) == 1


def test_employer_changes_application_status(app, client):
    owner, company = _employer(app)
    vacancy = make_vacancy(app, company, owner)
    student = make_user(app, email="student@example.com", nickname="student")
    with app.app_context():
        from careervibe.db import insert, utcnow

        insert(
            "applications",
            {
                "vacancy_id": vacancy,
                "user_id": student,
                "status": "new",
                "cover_letter": "Здравствуйте",
                "created_at": utcnow(),
                "updated_at": utcnow(),
            },
        )
    with app.app_context():
        from careervibe.db import query

        application_id = query("SELECT id FROM applications WHERE vacancy_id = ?", (vacancy,), one=True)["id"]
    login(client, "hr@example.com")
    response = client.post(f"/applications/{application_id}/status", data={"status": "shortlisted"})
    assert response.status_code == 302
    with app.app_context():
        from careervibe.db import query

        row = query("SELECT status FROM applications WHERE id = ?", (application_id,), one=True)
        assert row["status"] == "shortlisted"


def test_assessment_requires_resume(app, client):
    owner, company = _employer(app)
    vacancy = make_vacancy(app, company, owner)
    make_user(app, email="student@example.com", nickname="student")
    login(client, "student@example.com")
    response = client.post("/assessment", data={"vacancy_id": str(vacancy)}, follow_redirects=True)
    assert response.status_code == 200
    assert "резюме".encode() in response.data


def test_plan_limits_active_vacancies(app, client):
    owner, company = _employer(app, plan="free")
    make_vacancy(app, company, owner, title="Первая вакансия")
    login(client, "hr@example.com")
    response = client.post(
        "/jobs/new",
        data={
            "title": "Вторая вакансия",
            "description": "Описание второй вакансии для проверки лимита тарифа. "
            "Свободный тариф разрешает только одну активную публикацию.",
            "employment": "internship",
            "work_mode": "office",
            "publish": "1",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "активных вакансий".encode() in response.data


def test_talent_db_requires_paid_plan(app, client):
    owner, _company = _employer(app, plan="free")
    login(client, "hr@example.com")
    response = client.get("/talent")
    assert response.status_code == 200
    assert "тариф".encode() in response.data.lower()
