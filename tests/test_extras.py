"""Новые возможности: закладки, уведомления, кабинет вуза, аналитика."""
from __future__ import annotations

from conftest import login, logout, make_company, make_user, make_vacancy

from careervibe.db import query, utcnow


def _student_with_resume(app, email="anna@example.com", nickname="anna", **extra):
    user_id = make_user(app, email=email, nickname=nickname, first_name="Анна", **extra)
    with app.app_context():
        from careervibe.db import insert

        insert(
            "resumes",
            {
                "user_id": user_id,
                "title": "Стажёр-аналитик",
                "summary": "Учебные проекты по анализу данных и отчётности.",
                "skills": "sql, excel",
                "is_public": 1,
                "created_at": utcnow(),
                "updated_at": utcnow(),
            },
        )
    return user_id


def test_saved_vacancy_toggle(client, app):
    employer = make_user(app, email="hr@example.com", nickname="hr", role="employer")
    company = make_company(app, employer)
    vacancy = make_vacancy(app, company, employer)
    _student_with_resume(app)
    login(client, "anna@example.com")

    assert client.post(f"/jobs/{vacancy}/save").status_code == 302
    with app.app_context():
        assert query("SELECT COUNT(*) AS c FROM saved_vacancies", one=True)["c"] == 1
    page = client.get("/saved")
    assert page.status_code == 200
    assert "Стажёр-аналитик".encode() in page.data

    client.post(f"/jobs/{vacancy}/save")
    with app.app_context():
        assert query("SELECT COUNT(*) AS c FROM saved_vacancies", one=True)["c"] == 0


def test_application_creates_notification_for_employer(client, app):
    employer = make_user(app, email="hr2@example.com", nickname="hr2", role="employer")
    company = make_company(app, employer)
    vacancy = make_vacancy(app, company, employer, title="Аналитик данных")
    _student_with_resume(app, email="ivan@example.com", nickname="ivan")
    login(client, "ivan@example.com")
    response = client.post(f"/jobs/{vacancy}/apply", data={"cover_letter": "Хочу к вам на стажировку."})
    assert response.status_code == 302
    with app.app_context():
        row = query("SELECT * FROM notifications WHERE user_id = ?", (employer,), one=True)
    assert row is not None
    assert "Аналитик данных" in row["title"]

    # Работодатель видит счётчик и список уведомлений.
    client.post("/logout")
    login(client, "hr2@example.com")
    page = client.get("/notifications")
    assert page.status_code == 200
    assert "Аналитик данных".encode() in page.data
    client.post("/notifications/read")
    with app.app_context():
        assert query("SELECT COUNT(*) AS c FROM notifications WHERE is_read = 0", one=True)["c"] == 0


def test_answer_notifies_question_author(client, app):
    author = make_user(app, email="author@example.com", nickname="author", first_name="Пётр")
    make_user(app, email="reply@example.com", nickname="reply", first_name="Мария")
    with app.app_context():
        from careervibe.db import insert

        question_id = insert(
            "questions",
            {
                "user_id": author,
                "title": "Как оформить резюме без опыта?",
                "content": "Учусь на третьем курсе, опыта нет. Что писать?",
                "content_html": "<p>Учусь на третьем курсе, опыта нет. Что писать?</p>",
                "views": 0,
                "created_at": utcnow(),
                "updated_at": utcnow(),
            },
        )
    login(client, "reply@example.com")
    response = client.post(
        f"/questions/{question_id}/answers",
        data={"content": "Опишите учебные проекты и задачи, которые вы решали."},
    )
    assert response.status_code == 302
    with app.app_context():
        row = query("SELECT * FROM notifications WHERE user_id = ?", (author,), one=True)
    assert row is not None
    assert "ответ" in row["title"].lower()


def test_university_students_and_csv(client, app):
    owner = make_user(app, email="career@fa.ru", nickname="career", role="university")
    company = make_company(app, owner, name="Финансовый университет", kind="university")
    student = make_user(
        app,
        email="stud@fa.ru",
        nickname="stud",
        first_name="Ольга",
        last_name="Смирнова",
        university="Финансовый университет",
        faculty="Экономика",
        graduation_year=2027,
    )
    login(client, "career@fa.ru")
    page = client.get("/employer/students")
    assert page.status_code == 200
    assert "Смирнова".encode() in page.data

    csv_response = client.get("/employer/students.csv")
    assert csv_response.status_code == 200
    assert csv_response.headers["Content-Type"].startswith("text/csv")
    assert "Смирнова".encode() in csv_response.data

    # Соискателю кабинет вуза недоступен.
    client.post("/logout")
    login(client, "stud@fa.ru")
    assert client.get("/employer/students").status_code == 403
    assert client.get("/employer/analytics").status_code == 403
    with app.app_context():
        assert query("SELECT university FROM users WHERE id = ?", (student,), one=True)["university"] == (
            "Финансовый университет"
        )
    assert company


def test_employer_analytics(client, app):
    employer = make_user(app, email="hr3@example.com", nickname="hr3", role="employer")
    company = make_company(app, employer)
    vacancy = make_vacancy(app, company, employer)
    login(client, "hr3@example.com")
    page = client.get("/employer/analytics")
    assert page.status_code == 200
    assert "Аналитика откликов".encode() in page.data
    assert vacancy


def test_resume_print_page(client, app):
    _student_with_resume(app, email="print@example.com", nickname="printer")
    login(client, "print@example.com")
    page = client.get("/resume/print")
    assert page.status_code == 200
    assert "Печать или сохранить в PDF".encode() in page.data


def test_session_revoke_logs_out(client, app):
    make_user(app, email="revoke@example.com", nickname="revoker")
    login(client, "revoke@example.com")
    response = client.post("/settings/sessions/revoke")
    assert response.status_code == 302
    assert client.get("/dashboard").status_code == 302
    with app.app_context():
        assert query("SELECT session_version FROM users WHERE email = ?", ("revoke@example.com",), one=True)[
            "session_version"
        ] == 1


def test_logout_helper_still_works(client, app):
    make_user(app, email="bye@example.com", nickname="bye")
    login(client, "bye@example.com")
    logout(client)
    assert client.get("/dashboard").status_code == 302
