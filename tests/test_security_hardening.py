"""Защита от атак: подбор пароля, боты, заголовки, сессии."""
from __future__ import annotations

from conftest import PASSWORD, login, logout, make_user

from careervibe import create_app
from careervibe.config import TestConfig
from careervibe.db import init_db, insert, query, utcnow


def _app_with_guard(tmp_path, **overrides):
    database = tmp_path / "guard.db"
    uploads = tmp_path / "uploads"
    uploads.mkdir()

    class Config(TestConfig):
        DATABASE = str(database)
        UPLOAD_DIR = str(uploads)
        SITE_URL = "http://localhost"
        FORM_GUARD_ENABLED = True

    for key, value in overrides.items():
        setattr(Config, key, value)
    application = create_app(Config)
    with application.app_context():
        init_db()
    return application


def test_login_locked_after_failed_attempts(client, app):
    make_user(app, email="lock@example.com", nickname="locked")
    for _ in range(5):
        response = login(client, "lock@example.com", "WrongPass1")
        assert response.status_code == 401
    blocked = login(client, "lock@example.com", PASSWORD)
    assert blocked.status_code == 429
    assert "Слишком много попыток".encode() in blocked.data


def test_successful_login_clears_failures(client, app):
    make_user(app, email="clear@example.com", nickname="clearme")
    for _ in range(4):
        login(client, "clear@example.com", "WrongPass1")
    assert login(client, "clear@example.com", PASSWORD).status_code == 302
    logout(client)
    assert login(client, "clear@example.com", PASSWORD).status_code == 302


def test_bot_guard_rejects_form_without_token(tmp_path):
    application = _app_with_guard(tmp_path)
    client = application.test_client()
    with application.app_context():
        make_user(application, email="bot@example.com", nickname="botty")
    response = client.post("/login", data={"email": "bot@example.com", "password": PASSWORD})
    assert response.status_code == 400


def test_bot_guard_accepts_signed_form(tmp_path):
    application = _app_with_guard(tmp_path)
    client = application.test_client()
    with application.app_context():
        make_user(application, email="human@example.com", nickname="human")
    client.get("/login")
    with client.session_transaction() as session:
        csrf = session.get("_csrf_token")
    import hashlib
    import hmac
    import time

    stamp = str(int(time.time()) - 5)
    key = application.config["SECRET_KEY"].encode()
    signature = hmac.new(key, f"{stamp}:{csrf}".encode(), hashlib.sha256).hexdigest()[:32]
    response = client.post(
        "/login",
        data={
            "email": "human@example.com",
            "password": PASSWORD,
            "csrf_token": csrf,
            "_ts": f"{stamp}.{signature}",
            "website": "",
        },
    )
    assert response.status_code == 302


def test_honeypot_blocks_registration(tmp_path):
    application = _app_with_guard(tmp_path)
    client = application.test_client()
    client.get("/register")
    with client.session_transaction() as session:
        csrf = session.get("_csrf_token")
    response = client.post(
        "/register",
        data={
            "csrf_token": csrf,
            "account": "student",
            "first_name": "Бот",
            "nickname": "botreg",
            "email": "botreg@example.com",
            "password": "StrongPass1",
            "password_confirm": "StrongPass1",
            "agree": "on",
            "website": "http://spam.example",
        },
    )
    assert response.status_code == 400


def test_password_reset_invalidates_session(client, app):
    from careervibe.services import mailer

    make_user(app, email="sess@example.com", nickname="sessuser")
    login(client, "sess@example.com")
    with app.app_context():
        user = query("SELECT * FROM users WHERE email = ?", ("sess@example.com",), one=True)
        mailer.send_password_reset(user)
        message = mailer.outbox()[-1]
    import re
    from urllib.parse import urlparse

    link = re.search(r"https?://\S+", message.text)
    assert link is not None
    token_path = urlparse(link.group(0)).path
    response = client.post(token_path, data={"password": "BrandNewPass1", "password_confirm": "BrandNewPass1"})
    assert response.status_code == 302
    with app.app_context():
        version = query("SELECT session_version FROM users WHERE email = ?", ("sess@example.com",), one=True)
    assert version["session_version"] == 1
    # Текущая сессия больше не действует: приватная страница отправляет на вход.
    assert client.get("/dashboard").status_code == 302


def test_security_headers_present(client):
    response = client.get("/")
    assert response.headers["Cross-Origin-Opener-Policy"] == "same-origin"
    assert response.headers["Cross-Origin-Resource-Policy"] == "same-origin"
    assert response.headers["X-Permitted-Cross-Domain-Policies"] == "none"
    assert "object-src 'none'" in response.headers["Content-Security-Policy"]


def test_security_txt(client):
    response = client.get("/.well-known/security.txt")
    assert response.status_code == 200
    body = response.data.decode()
    assert "Contact: mailto:" in body
    assert "Canonical:" in body


def test_uploaded_file_is_attachment(client, app, tmp_path):
    make_user(app, email="files@example.com", nickname="files")
    upload_dir = app.config["UPLOAD_DIR"]
    name = "a" * 32 + ".pdf"
    (__import__("pathlib").Path(upload_dir) / name).write_bytes(b"%PDF-1.4 test")
    with app.app_context():
        insert(
            "attachments",
            {
                "user_id": 1,
                "stored_name": name,
                "original_name": "doc.pdf",
                "mime": "application/pdf",
                "size": 12,
                "created_at": utcnow(),
            },
        )
    response = client.get(f"/uploads/{name}")
    assert response.status_code == 200
    assert response.headers["Content-Disposition"] == "attachment"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
