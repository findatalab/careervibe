"""Кабинет работодателя: компания, вакансии, отклики, тарифы, продвижение."""
from __future__ import annotations

from conftest import login, make_company, make_user, make_vacancy

from careervibe.db import query, scalar


def _employer(app, plan="start"):
    user_id = make_user(app, email="hr@example.com", nickname="hr", role="employer")
    company = make_company(app, user_id, name="Северный банк", plan=plan)
    return user_id, company


def test_employer_dashboard_and_pages(app, client):
    user_id, company = _employer(app)
    make_vacancy(app, company, user_id)
    login(client, "hr@example.com")

    for url in ["/employer", "/employer/company", "/employer/vacancies", "/employer/billing"]:
        response = client.get(url)
        assert response.status_code == 200, url

    page = client.get("/employer").get_data(as_text=True)
    assert "Северный банк" in page
    assert "Тариф" in page


def test_employer_saves_company_profile(app, client):
    _employer(app)
    login(client, "hr@example.com")
    response = client.post(
        "/employer/company",
        data={
            "name": "Северный банк",
            "kind": "company",
            "inn": "7701234567",
            "city": "Москва",
            "industry": "Банки",
            "description": "Универсальный банк с программой стажировок для студентов.",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    with app.app_context():
        row = query("SELECT inn, description FROM companies WHERE owner_id IS NOT NULL", one=True)
    assert row["inn"] == "7701234567"


def test_student_cannot_open_employer_pages(app, client):
    make_user(app, email="student@example.com", nickname="student")
    login(client, "student@example.com")
    assert client.get("/employer").status_code == 403
    assert client.get("/jobs/new").status_code == 403
    assert client.get("/talent").status_code == 403


def test_application_status_flow(app, client):
    employer_id, company = _employer(app)
    vacancy = make_vacancy(app, company, employer_id)
    student_id = make_user(app, email="student@example.com", nickname="student", city="Москва")
    with app.app_context():
        from careervibe.db import insert, utcnow

        application_id = insert(
            "applications",
            {
                "vacancy_id": vacancy,
                "user_id": student_id,
                "status": "new",
                "cover_letter": "Хочу на стажировку в аналитику.",
                "created_at": utcnow(),
                "updated_at": utcnow(),
            },
        )

    login(client, "hr@example.com")
    page = client.get(f"/jobs/{vacancy}/applications").get_data(as_text=True)
    assert "Иван" in page

    response = client.post(f"/applications/{application_id}/status", data={"status": "invited"})
    assert response.status_code == 302
    with app.app_context():
        status = query("SELECT status FROM applications WHERE id = ?", (application_id,), one=True)["status"]
    assert status == "invited"


def test_boost_requires_paid_plan(app, client):
    user_id, company = _employer(app, plan="free")
    vacancy = make_vacancy(app, company, user_id)
    login(client, "hr@example.com")
    response = client.post(f"/employer/boost/{vacancy}", follow_redirects=True)
    text = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "тариф" in text.lower()
    with app.app_context():
        boosted = scalar("SELECT COUNT(*) FROM boosts")
    assert boosted == 0


def test_boost_works_on_start_plan(app, client):
    user_id, company = _employer(app, plan="start")
    vacancy = make_vacancy(app, company, user_id)
    login(client, "hr@example.com")
    client.post(f"/employer/boost/{vacancy}", follow_redirects=True)
    with app.app_context():
        assert scalar("SELECT COUNT(*) FROM boosts") == 1
        row = query("SELECT boosted_until FROM vacancies WHERE id = ?", (vacancy,), one=True)
    assert row["boosted_until"]
