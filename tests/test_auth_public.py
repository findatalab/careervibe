"""Публичные страницы, вход и регистрация."""
from __future__ import annotations

from conftest import PASSWORD, login, make_company, make_user, make_vacancy


def test_public_pages_ok(client):
    for path in ["/", "/jobs", "/community", "/companies", "/tags", "/search", "/rules", "/help", "/contacts", "/privacy", "/healthz", "/robots.txt", "/sitemap.xml"]:
        response = client.get(path)
        assert response.status_code == 200, path


def test_security_headers(client):
    response = client.get("/")
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert "Content-Security-Policy" in response.headers
    assert response.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert response.headers["X-Request-ID"]


def test_unknown_page_returns_custom_404(client):
    response = client.get("/no-such-page")
    assert response.status_code == 404
    assert "Страница не найдена".encode() in response.data


def test_healthz_reports_ok(client):
    assert client.get("/healthz").get_json()["status"] == "ok"


def test_register_and_login(app, client):
    response = client.post(
        "/register",
        data={
            "account": "student",
            "first_name": "Иван",
            "last_name": "Петров",
            "nickname": "ivan.petrov",
            "email": "ivan@example.com",
            "password": "StrongPass123",
            "password_confirm": "StrongPass123",
            "agree": "on",
        },
    )
    assert response.status_code == 302

    client.post("/logout")
    assert login(client, "ivan@example.com", "StrongPass123").status_code == 302
    assert client.get("/dashboard").status_code == 200


def test_register_rejects_weak_password(client):
    response = client.post(
        "/register",
        data={
            "account": "student",
            "first_name": "Иван",
            "last_name": "Петров",
            "nickname": "weak.pass",
            "email": "weak@example.com",
            "password": "123",
            "password_confirm": "123",
            "agree": "on",
        },
    )
    assert response.status_code == 200
    assert "8 символов".encode() in response.data


def test_register_requires_unique_email(app, client):
    make_user(app, email="dup@example.com", nickname="first")
    response = client.post(
        "/register",
        data={
            "account": "student",
            "first_name": "Второй",
            "last_name": "Пользователь",
            "nickname": "second",
            "email": "DUP@example.com",
            "password": "StrongPass123",
            "password_confirm": "StrongPass123",
            "agree": "on",
        },
    )
    assert response.status_code == 200
    assert "уже существует".encode() in response.data


def test_login_rejects_wrong_password(app, client):
    make_user(app, email="user@example.com", nickname="user")
    assert login(client, "user@example.com", "wrong-password").status_code == 401


def test_private_page_redirects_anonymous(client):
    response = client.get("/dashboard")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_vacancy_page_shows_company(app, client):
    owner = make_user(app, email="hr@example.com", nickname="hr", role="employer")
    company = make_company(app, owner)
    vacancy = make_vacancy(app, company, owner)
    response = client.get(f"/jobs/{vacancy}")
    assert response.status_code == 200
    assert "Стажёр-аналитик".encode() in response.data
    assert "Тестовая компания".encode() in response.data
