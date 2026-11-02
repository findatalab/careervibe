"""Защитные механизмы: CSRF, загрузки, редиректы, ограничения запросов."""
from __future__ import annotations

import io

import pytest

from careervibe import create_app
from careervibe.config import TestConfig
from careervibe.db import init_db
from careervibe.security import safe_next, validate_upload
from conftest import login, make_user


@pytest.fixture()
def strict_app(tmp_path):
    class Config(TestConfig):
        DATABASE = str(tmp_path / "strict.db")
        UPLOAD_DIR = str(tmp_path / "uploads")
        CSRF_ENABLED = True
        RATELIMIT_ENABLED = True

    (tmp_path / "uploads").mkdir()
    application = create_app(Config)
    with application.app_context():
        init_db()
    make_user(application, email="csrf@example.com", nickname="csrf")
    return application


def test_post_without_csrf_is_rejected(strict_app):
    client = strict_app.test_client()
    response = client.post("/login", data={"email": "csrf@example.com", "password": "TestPass123"})
    assert response.status_code == 400


def test_post_with_csrf_token_passes(strict_app):
    client = strict_app.test_client()
    page = client.get("/login")
    token = _csrf_from(page.data.decode())
    assert token
    response = client.post(
        "/login",
        data={"email": "csrf@example.com", "password": "TestPass123", "csrf_token": token},
    )
    assert response.status_code == 302


def test_session_cookie_flags(client):
    response = client.get("/login")
    cookie = response.headers.get("Set-Cookie", "")
    assert "HttpOnly" in cookie
    assert "SameSite=Lax" in cookie


def test_validate_upload_rejects_fake_png(app):
    with app.test_request_context():
        fake = _storage(b"<script>alert(1)</script>", "screenshot.png")
        with pytest.raises(ValueError):
            validate_upload(fake)

        fake_pdf = _storage(b"MZ\x90\x00", "resume.pdf")
        with pytest.raises(ValueError):
            validate_upload(fake_pdf)

        good = _storage(b"\x89PNG\r\n\x1a\n" + b"0" * 32, "avatar.png")
        ext, mime = validate_upload(good, images_only=True)
        assert ext == "png"
        assert mime == "image/png"


def test_avatar_rejects_documents(app):
    with app.test_request_context():
        doc = _storage(b"%PDF-1.7\n", "cv.pdf")
        with pytest.raises(ValueError):
            validate_upload(doc, images_only=True)


def test_safe_next_blocks_external_urls():
    assert safe_next("https://evil.example/steal") == "/"
    assert safe_next("//evil.example") == "/"
    assert safe_next("/jobs?page=2") == "/jobs?page=2"
    assert safe_next(None, "/fallback") == "/fallback"


def test_rate_limit_login(strict_app):
    client = strict_app.test_client()
    page = client.get("/login").data.decode()
    token = _csrf_from(page)
    statuses = []
    for _ in range(8):
        response = client.post(
            "/login",
            data={"email": "csrf@example.com", "password": "wrong-pass", "csrf_token": token},
        )
        statuses.append(response.status_code)
        if response.status_code == 429:
            break
    assert 429 in statuses


def _storage(head: bytes, filename: str):
    from werkzeug.datastructures import FileStorage

    return FileStorage(stream=io.BytesIO(head), filename=filename)


def _csrf_from(html: str) -> str:
    marker = 'name="csrf_token" value="'
    start = html.find(marker)
    if start == -1:
        return ""
    start += len(marker)
    return html[start : html.find('"', start)]
