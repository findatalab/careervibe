"""Админ-панель: доступ, модерация жалоб, роли, блокировки, подтверждение компаний."""
from __future__ import annotations

from conftest import login, make_company, make_user, make_vacancy

from careervibe.db import insert, query, scalar, utcnow


def _admin(app):
    return make_user(app, email="admin@example.com", nickname="admin", role="admin")


def test_admin_pages_open_for_admin_only(app, client):
    _admin(app)
    make_user(app, email="student@example.com", nickname="student")

    login(client, "student@example.com")
    assert client.get("/admin").status_code == 403

    client.post("/logout")
    login(client, "admin@example.com")
    for url in ["/admin", "/admin/reports", "/admin/users", "/admin/companies", "/admin/vacancies", "/admin/audit"]:
        assert client.get(url).status_code == 200, url


def test_moderator_resolves_report(app, client):
    _admin(app)
    reporter = make_user(app, email="student@example.com", nickname="student")
    with app.app_context():
        report_id = insert(
            "reports",
            {
                "reporter_id": reporter,
                "entity_type": "question",
                "entity_id": 1,
                "reason": "Спам или реклама",
                "status": "open",
                "created_at": utcnow(),
            },
        )
    login(client, "admin@example.com")
    page = client.get("/admin/reports").get_data(as_text=True)
    assert "Спам" in page

    response = client.post(f"/admin/reports/{report_id}", data={"action": "resolved"})
    assert response.status_code == 302
    with app.app_context():
        status = query("SELECT status FROM reports WHERE id = ?", (report_id,), one=True)["status"]
    assert status == "resolved"


def test_blocked_user_cannot_login(app, client):
    _admin(app)
    user_id = make_user(app, email="student@example.com", nickname="student")
    login(client, "admin@example.com")
    response = client.post(f"/admin/users/{user_id}/status", data={"action": "block"})
    assert response.status_code == 302
    with app.app_context():
        assert scalar("SELECT is_active FROM users WHERE id = ?", (user_id,)) == 0

    client.post("/logout")
    response = client.post("/login", data={"email": "student@example.com", "password": "TestPass123"})
    assert response.status_code == 403
    assert "заблокирована".encode() in response.data


def test_admin_cannot_block_self(app, client):
    admin_id = _admin(app)
    login(client, "admin@example.com")
    client.post(f"/admin/users/{admin_id}/status", data={"action": "block"})
    with app.app_context():
        assert scalar("SELECT is_active FROM users WHERE id = ?", (admin_id,)) == 1


def test_company_verification_toggle(app, client):
    _admin(app)
    owner = make_user(app, email="hr@example.com", nickname="hr", role="employer")
    company = make_company(app, owner, name="Лаборатория")
    login(client, "admin@example.com")
    client.post(f"/admin/companies/{company}/verify")
    with app.app_context():
        assert scalar("SELECT is_verified FROM companies WHERE id = ?", (company,)) == 0


def test_admin_sees_vacancy_and_can_archive(app, client):
    _admin(app)
    owner = make_user(app, email="hr@example.com", nickname="hr", role="employer")
    company = make_company(app, owner)
    vacancy = make_vacancy(app, company, owner)
    login(client, "admin@example.com")
    page = client.get("/admin/vacancies").get_data(as_text=True)
    assert "Стажёр-аналитик" in page
    client.post(f"/admin/vacancies/{vacancy}/status", data={"status": "archived"})
    with app.app_context():
        assert query("SELECT status FROM vacancies WHERE id = ?", (vacancy,), one=True)["status"] == "archived"
