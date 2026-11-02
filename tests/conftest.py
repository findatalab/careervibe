"""Общие фикстуры: приложение с временной базой и помощники для входа."""
from __future__ import annotations

import pytest
from werkzeug.security import generate_password_hash

from careervibe import create_app
from careervibe.config import TestConfig
from careervibe.db import execute, init_db, insert, utcnow

PASSWORD = "TestPass123"


@pytest.fixture()
def app(tmp_path):
    database = tmp_path / "test.db"
    uploads = tmp_path / "uploads"
    uploads.mkdir()

    class Config(TestConfig):
        DATABASE = str(database)
        UPLOAD_DIR = str(uploads)
        SITE_URL = "http://localhost"

    application = create_app(Config)
    with application.app_context():
        init_db()
    yield application


@pytest.fixture()
def client(app):
    return app.test_client()


def make_user(app, email="student@example.com", nickname="student", role="student", **extra):
    with app.app_context():
        values = {
            "email": email,
            "nickname": nickname,
            "password_hash": generate_password_hash(PASSWORD),
            "role": role,
            "first_name": extra.get("first_name", "Иван"),
            "last_name": extra.get("last_name", "Петров"),
            "is_active": 1,
            "created_at": utcnow(),
            "updated_at": utcnow(),
        }
        values.update(extra)
        return insert("users", values)


def make_company(app, owner_id, name="Тестовая компания", plan="free", **extra):
    with app.app_context():
        values = {
            "owner_id": owner_id,
            "name": name,
            "slug": extra.get("slug", name.lower().replace(" ", "-")),
            "kind": "company",
            "plan": plan,
            "is_verified": 1,
            "created_at": utcnow(),
            "updated_at": utcnow(),
        }
        values.update(extra)
        return insert("companies", values)


def make_vacancy(app, company_id, author_id, title="Стажёр-аналитик", status="published", **extra):
    with app.app_context():
        values = {
            "company_id": company_id,
            "author_id": author_id,
            "title": title,
            "description": "Работа со данными, отчётами и задачами аналитики. "
            "Стажировка с наставником и понятными сроками.",
            "employment": "internship",
            "work_mode": "office",
            "city": "Москва",
            "skills": "sql, excel",
            "status": status,
            "views": 0,
            "created_at": utcnow(),
            "updated_at": utcnow(),
            "published_at": utcnow() if status == "published" else None,
        }
        values.update(extra)
        return insert("vacancies", values)


def login(client, email, password=PASSWORD):
    return client.post("/login", data={"email": email, "password": password})


def logout(client):
    return client.post("/logout")


def set_best(app, answer_id, value=1):
    with app.app_context():
        execute("UPDATE answers SET is_best = ? WHERE id = ?", (value, answer_id))
