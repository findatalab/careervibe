"""Почта: подтверждение адреса, повторная отправка, восстановление пароля."""
from __future__ import annotations

import re
from urllib.parse import urlparse

from conftest import PASSWORD, login, make_user

from careervibe.db import query, scalar
from careervibe.services import mailer

LINK = re.compile(r"https?://[^\s]+")


def _last_link(app) -> str:
    with app.app_context():
        letters = mailer.outbox()
    assert letters, "письмо не отправлено"
    match = LINK.search(letters[-1].text)
    assert match, "в письме нет ссылки"
    return urlparse(match.group(0)).path


def _register(client, email="student@example.com", nickname="student", password=PASSWORD):
    return client.post(
        "/register",
        data={
            "account": "student",
            "first_name": "Иван",
            "last_name": "Петров",
            "nickname": nickname,
            "email": email,
            "password": password,
            "password_confirm": password,
            "agree": "on",
        },
        follow_redirects=True,
    )


def test_registration_sends_verification_letter(app, client):
    response = _register(client)
    assert response.status_code == 200
    text = response.get_data(as_text=True)
    assert "подтверждения почты" in text

    with app.app_context():
        letters = mailer.outbox()
        assert len(letters) == 1
        assert letters[0].to == "student@example.com"
        assert "Подтвердите почту" in letters[0].subject
        row = query("SELECT email_verified_at FROM users WHERE email = ?", ("student@example.com",), one=True)
    assert row["email_verified_at"] is None


def test_verification_link_marks_email_confirmed(app, client):
    _register(client)
    path = _last_link(app)

    client.post("/logout")
    response = client.get(path, follow_redirects=True)
    assert response.status_code == 200
    assert "Почта подтверждена" in response.get_data(as_text=True)

    with app.app_context():
        value = scalar("SELECT COUNT(*) FROM users WHERE email_verified_at IS NOT NULL")
    assert value == 1


def test_verification_link_is_single_use(app, client):
    _register(client)
    path = _last_link(app)
    client.get(path)
    second = client.get(path, follow_redirects=True)
    assert "недействительна" in second.get_data(as_text=True)


def test_expired_verification_token_rejected(app, client):
    _register(client)
    path = _last_link(app)
    with app.app_context():
        from careervibe.db import execute

        execute("UPDATE email_tokens SET expires_at = '2000-01-01T00:00:00Z'")
    response = client.get(path, follow_redirects=True)
    assert "недействительна" in response.get_data(as_text=True)


def test_resend_requires_authorisation(client):
    response = client.post("/verify/resend")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_resend_sends_second_letter(app, client):
    _register(client)
    client.post("/verify/resend", follow_redirects=True)
    with app.app_context():
        assert len(mailer.outbox()) == 2


def test_forgot_password_hides_unknown_email(app, client):
    response = client.post("/password/forgot", data={"email": "nobody@example.com"}, follow_redirects=True)
    assert response.status_code == 200
    assert "Если такая почта есть в системе" in response.get_data(as_text=True)
    with app.app_context():
        assert mailer.outbox() == []


def test_password_reset_flow(app, client):
    make_user(app, email="student@example.com", nickname="student")
    client.post("/password/forgot", data={"email": "student@example.com"})
    path = _last_link(app)

    page = client.get(path)
    assert page.status_code == 200
    assert "Новый пароль" in page.get_data(as_text=True)

    response = client.post(
        path,
        data={"password": "NewPassword123", "password_confirm": "NewPassword123"},
        follow_redirects=True,
    )
    assert "Пароль изменён" in response.get_data(as_text=True)

    login(client, "student@example.com")
    assert client.get("/dashboard").status_code == 401 or client.get("/dashboard").status_code == 302


def test_reset_rejects_weak_password(app, client):
    make_user(app, email="student@example.com", nickname="student")
    client.post("/password/forgot", data={"email": "student@example.com"})
    path = _last_link(app)
    response = client.post(path, data={"password": "12345678", "password_confirm": "12345678"})
    assert response.status_code == 400
    assert "Пароль" in response.get_data(as_text=True)


def test_mailer_disabled_backend(app):
    app.config["MAIL_BACKEND"] = "disabled"
    with app.app_context():
        assert mailer.send(mailer.Mail(to="a@b.c", subject="s", text="t")) is False


def test_smtp_failure_does_not_break_registration(app, client):
    app.config.update(
        MAIL_BACKEND="smtp",
        MAIL_HOST="127.0.0.1",
        MAIL_PORT=1,
        MAIL_TIMEOUT=2,
        MAIL_USE_TLS=False,
        MAIL_USE_SSL=False,
    )
    response = _register(client, email="offline@example.com", nickname="offline")
    assert response.status_code == 200
    assert "отправить не удалось" in response.get_data(as_text=True)

    with app.app_context():
        row = query("SELECT id FROM users WHERE email = ?", ("offline@example.com",), one=True)
    assert row is not None
