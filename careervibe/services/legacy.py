"""Перенос данных из первой версии CareerVibe (v1) в схему 2.0.

Первая версия хранила сообщество в SQLite с другим набором таблиц: у пользователей не было
ролей и профиля, у вопросов — только markdown-текст, у вложений — путь к файлу в
`static/uploads`. Перенос делается один раз и не трогает исходную базу: она открывается
только на чтение.
"""
from __future__ import annotations

import mimetypes
import os
import secrets
import shutil
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone

from flask import current_app

from ..db import execute, insert, query, utcnow


@dataclass
class ImportReport:
    users: int = 0
    skipped_users: int = 0
    questions: int = 0
    answers: int = 0
    tags: int = 0
    votes: int = 0
    attachments: int = 0
    missing_files: int = 0
    warnings: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        return [
            f"Пользователи: {self.users} (пропущено: {self.skipped_users})",
            f"Вопросы: {self.questions}",
            f"Ответы: {self.answers}",
            f"Теги: {self.tags}",
            f"Голоса: {self.votes}",
            f"Вложения: {self.attachments} (файлов не найдено: {self.missing_files})",
        ]


def _is_legacy(conn: sqlite3.Connection) -> bool:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
    return bool(columns) and "role" not in columns


def _iso(value) -> str:
    """Приводит `YYYY-MM-DD HH:MM:SS` из v1 к ISO-8601 UTC."""
    if not value:
        return utcnow()
    text = str(value).strip().replace(" ", "T")
    if text.endswith("Z"):
        return text
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return utcnow()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _unique_nickname(nickname: str, email: str) -> str:
    base = (nickname or email.split("@")[0] or "user").strip()[:32] or "user"
    candidate = base
    suffix = 1
    while query("SELECT 1 FROM users WHERE nickname = ?", (candidate,), one=True):
        suffix += 1
        tail = f"-{suffix}"
        candidate = base[: 32 - len(tail)] + tail
    return candidate


def _copy_attachment(source: str, upload_dir: str) -> tuple[str, int] | None:
    if not os.path.isfile(source):
        return None
    extension = os.path.splitext(source)[1].lower()
    stored = f"{secrets.token_hex(16)}{extension}"
    os.makedirs(upload_dir, exist_ok=True)
    shutil.copy2(source, os.path.join(upload_dir, stored))
    return stored, os.path.getsize(source)


def import_v1(database: str, uploads: str = "") -> ImportReport:
    """Импортирует сообщество из базы первой версии. Возвращает отчёт."""
    report = ImportReport()
    if not os.path.isfile(database):
        raise FileNotFoundError(f"Файл базы не найден: {database}")

    legacy = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    legacy.row_factory = sqlite3.Row
    try:
        if not _is_legacy(legacy):
            raise ValueError("Похоже, это уже база версии 2.0 — импорт не нужен")

        from ..utils import render_markdown

        upload_dir = current_app.config["UPLOAD_DIR"]
        user_map: dict[int, int] = {}
        now = utcnow()

        for row in legacy.execute("SELECT * FROM users ORDER BY id"):
            email = (row["email"] or "").strip().lower()
            if not email or query("SELECT 1 FROM users WHERE email = ?", (email,), one=True):
                report.skipped_users += 1
                continue
            nickname = _unique_nickname(row["nickname"], email)
            bio = (row["bio"] or "").strip()
            user_map[row["id"]] = insert(
                "users",
                {
                    "email": email,
                    "password_hash": row["password_hash"],
                    "role": "student",
                    "nickname": nickname,
                    "bio": bio,
                    "avatar": "",
                    "is_active": 1,
                    "email_verified_at": now,
                    "created_at": _iso(row["created_at"]),
                    "updated_at": now,
                },
            )
            report.users += 1

        legacy_users = {row[0] for row in legacy.execute("SELECT id FROM users")}
        if legacy_users - set(user_map):
            report.warnings.append(
                f"{len(legacy_users - set(user_map))} пользователей не перенесены: почта занята"
            )

        question_map: dict[int, int] = {}
        for row in legacy.execute("SELECT * FROM questions ORDER BY id"):
            author = user_map.get(row["user_id"])
            if author is None:
                continue
            content = (row["content"] or "").strip()
            question_map[row["id"]] = insert(
                "questions",
                {
                    "user_id": author,
                    "title": (row["title"] or "").strip()[:140],
                    "content": content,
                    "content_html": render_markdown(content),
                    "views": int(row["views"] or 0),
                    "created_at": _iso(row["created_at"]),
                    "updated_at": _iso(row["updated_at"] or row["created_at"]),
                },
            )
            report.questions += 1

        answer_map: dict[int, int] = {}
        pending_parents: list[tuple[int, int]] = []
        for row in legacy.execute("SELECT * FROM answers ORDER BY id"):
            question = question_map.get(row["question_id"])
            author = user_map.get(row["user_id"])
            if question is None or author is None:
                continue
            content = (row["content"] or "").strip()
            new_id = insert(
                "answers",
                {
                    "question_id": question,
                    "user_id": author,
                    "parent_answer_id": None,
                    "content": content,
                    "content_html": render_markdown(content),
                    "is_best": 1 if row["is_best"] else 0,
                    "created_at": _iso(row["created_at"]),
                    "updated_at": _iso(row["updated_at"] or row["created_at"]),
                },
            )
            answer_map[row["id"]] = new_id
            if row["parent_answer_id"]:
                pending_parents.append((new_id, row["parent_answer_id"]))
            report.answers += 1

        for new_id, parent_legacy in pending_parents:
            parent = answer_map.get(parent_legacy)
            if parent:
                execute("UPDATE answers SET parent_answer_id = ? WHERE id = ?", (parent, new_id))

        tag_map: dict[int, int] = {}
        for row in legacy.execute("SELECT * FROM tags ORDER BY id"):
            name = (row["name"] or "").strip().lower()[:30]
            if not name:
                continue
            existing = query("SELECT id FROM tags WHERE name = ?", (name,), one=True)
            if existing:
                tag_map[row["id"]] = existing["id"]
                continue
            tag_map[row["id"]] = insert("tags", {"name": name, "created_at": now})
            report.tags += 1

        for row in legacy.execute("SELECT question_id, tag_id FROM question_tags"):
            question = question_map.get(row["question_id"])
            tag = tag_map.get(row["tag_id"])
            if question and tag:
                execute(
                    "INSERT OR IGNORE INTO question_tags (question_id, tag_id) VALUES (?, ?)",
                    (question, tag),
                )

        for row in legacy.execute("SELECT * FROM question_votes"):
            question = question_map.get(row["question_id"])
            user = user_map.get(row["user_id"])
            value = 1 if int(row["vote"] or 1) >= 0 else -1
            if question and user:
                execute(
                    "INSERT OR IGNORE INTO question_votes (user_id, question_id, value, created_at)"
                    " VALUES (?, ?, ?, ?)",
                    (user, question, value, now),
                )
                report.votes += 1

        for row in legacy.execute("SELECT * FROM answer_votes"):
            answer = answer_map.get(row["answer_id"])
            user = user_map.get(row["user_id"])
            value = 1 if int(row["vote"] or 1) >= 0 else -1
            if answer and user:
                execute(
                    "INSERT OR IGNORE INTO answer_votes (user_id, answer_id, value, created_at)"
                    " VALUES (?, ?, ?, ?)",
                    (user, answer, value, now),
                )
                report.votes += 1

        for row in legacy.execute("SELECT * FROM attachments ORDER BY id"):
            author = user_map.get(row["user_id"]) if row["user_id"] else None
            if author is None:
                continue
            question = question_map.get(row["question_id"]) if row["question_id"] else None
            answer = answer_map.get(row["answer_id"]) if row["answer_id"] else None
            if not question and not answer:
                continue
            name = row["filename"] or row["original_filename"] or ""
            source = os.path.join(uploads, os.path.basename(name)) if uploads else ""
            copied = _copy_attachment(source, upload_dir) if source else None
            if copied is None:
                report.missing_files += 1
                continue
            stored, size = copied
            original = row["original_filename"] or name
            mime = mimetypes.guess_type(original)[0] or "application/octet-stream"
            insert(
                "attachments",
                {
                    "user_id": author,
                    "question_id": question,
                    "answer_id": answer,
                    "stored_name": stored,
                    "original_name": original,
                    "mime": mime,
                    "size": size,
                    "created_at": _iso(row["created_at"]),
                },
            )
            report.attachments += 1

        return report
    finally:
        legacy.close()
