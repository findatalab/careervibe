"""Перенос данных первой версии: пользователи, вопросы, ответы, файлы."""
from __future__ import annotations

import os
import sqlite3

from werkzeug.security import generate_password_hash

from careervibe.services.legacy import import_v1

LEGACY_SCHEMA = """
CREATE TABLE users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT UNIQUE NOT NULL,
    nickname TEXT UNIQUE NOT NULL,
    avatar TEXT,
    bio TEXT,
    password_hash TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP,
    views INTEGER DEFAULT 0,
    votes INTEGER DEFAULT 0
);
CREATE TABLE answers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    content TEXT NOT NULL,
    question_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    parent_answer_id INTEGER,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP,
    votes INTEGER DEFAULT 0,
    is_best BOOLEAN DEFAULT 0
);
CREATE TABLE tags (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL);
CREATE TABLE question_tags (
    question_id INTEGER, tag_id INTEGER, PRIMARY KEY (question_id, tag_id)
);
CREATE TABLE question_votes (user_id INTEGER, question_id INTEGER, vote INTEGER DEFAULT 1,
    PRIMARY KEY (user_id, question_id));
CREATE TABLE answer_votes (user_id INTEGER, answer_id INTEGER, vote INTEGER DEFAULT 1,
    PRIMARY KEY (user_id, answer_id));
CREATE TABLE attachments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    question_id INTEGER,
    answer_id INTEGER,
    filename TEXT NOT NULL,
    original_filename TEXT NOT NULL,
    filepath TEXT NOT NULL,
    user_id INTEGER,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
"""


def _legacy_database(tmp_path):
    database = tmp_path / "careervibe-v1.db"
    connection = sqlite3.connect(database)
    connection.executescript(LEGACY_SCHEMA)
    connection.execute(
        "INSERT INTO users (email, nickname, bio, password_hash) VALUES (?, ?, ?, ?)",
        ("Old.User@Example.RU", "olduser", "Студент 4 курса", generate_password_hash("OldPass123", method="scrypt")),
    )
    connection.execute(
        "INSERT INTO users (email, nickname, password_hash) VALUES (?, ?, ?)",
        ("second@example.ru", "second", generate_password_hash("OldPass123", method="scrypt")),
    )
    connection.execute(
        "INSERT INTO questions (title, content, user_id, views) VALUES (?, ?, ?, ?)",
        ("Как оформить резюме без опыта?", "Нет работы по специальности.\n\nЧто писать?", 1, 42),
    )
    connection.execute(
        "INSERT INTO answers (content, question_id, user_id, is_best) VALUES (?, ?, ?, ?)",
        ("Опишите учебные проекты и результат.", 1, 2, 1),
    )
    connection.execute(
        "INSERT INTO answers (content, question_id, user_id, parent_answer_id) VALUES (?, ?, ?, ?)",
        ("Добавлю: курсы тоже считаются.", 1, 1, 1),
    )
    connection.execute("INSERT INTO tags (name) VALUES ('резюме'), ('стажировка')")
    connection.execute("INSERT INTO question_tags VALUES (1, 1), (1, 2)")
    connection.execute("INSERT INTO question_votes VALUES (1, 1, 1), (2, 1, -1)")
    connection.execute("INSERT INTO answer_votes VALUES (1, 1, 1)")
    uploads = tmp_path / "legacy-uploads"
    uploads.mkdir()
    (uploads / "abc123.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    connection.execute(
        "INSERT INTO attachments (question_id, filename, original_filename, filepath, user_id)"
        " VALUES (1, 'abc123.png', 'resume.png', 'static/uploads/abc123.png', 1)",
    )
    connection.commit()
    connection.close()
    return database, uploads


def test_import_v1_copies_community(app, tmp_path):
    database, uploads = _legacy_database(tmp_path)

    with app.app_context():
        report = import_v1(str(database), str(uploads))

    assert (report.users, report.questions, report.answers) == (2, 1, 2)
    assert report.tags == 2 and report.votes == 3 and report.attachments == 1

    with app.app_context():
        from careervibe.db import query

        user = query("SELECT * FROM users WHERE email = ?", ("old.user@example.ru",), one=True)
        question = query("SELECT * FROM questions", one=True)
        answers = query("SELECT * FROM answers ORDER BY id")
        attachment = query("SELECT * FROM attachments", one=True)
        votes = query("SELECT SUM(value) AS total FROM question_votes", one=True)

    assert user["nickname"] == "olduser" and user["email_verified_at"]
    assert question["views"] == 42 and "<p>" in question["content_html"]
    assert answers[1]["parent_answer_id"] == answers[0]["id"]
    assert answers[0]["is_best"] == 1
    assert votes["total"] == 0  # 1 и -1 сохранились как есть
    assert len(attachment["stored_name"]) == 36 and attachment["mime"] == "image/png"
    assert os.path.isfile(os.path.join(app.config["UPLOAD_DIR"], attachment["stored_name"]))


def test_import_keeps_old_password(app, client, tmp_path):
    database, uploads = _legacy_database(tmp_path)
    with app.app_context():
        import_v1(str(database), str(uploads))

    response = client.post(
        "/login",
        data={"email": "old.user@example.ru", "password": "OldPass123"},
        follow_redirects=False,
    )
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/dashboard")


def test_import_refuses_second_version_database(app):
    with app.app_context():
        from careervibe.services.legacy import import_v1 as run

        try:
            run(app.config["DATABASE"])
        except ValueError as error:
            assert "версии 2.0" in str(error)
        else:  # pragma: no cover - защита от ложного прохождения
            raise AssertionError("Импорт должен отказаться от базы 2.0")
