"""Сообщество: вопросы, ответы, голоса, теги, поиск."""
from __future__ import annotations

import re
from pathlib import Path

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from ..auth import current_user, is_admin, login_required
from ..db import execute, insert, query, scalar, utcnow
from ..security import rate_limit, safe_next, store_upload
from ..services import notifications
from ..services.audit import log_event
from ..utils import like_pattern, normalize_skills, paginate, render_markdown

bp = Blueprint("community", __name__)

TAG_RE = re.compile(r"^[A-Za-zА-Яа-яЁё0-9 .+#_-]{2,30}$")


def _back(fallback: str = "/community") -> str:
    return safe_next(request.form.get("next") or request.referrer, fallback)


def _tags_raw(value: str) -> str:
    return ", ".join(_parse_tags(value))


def _parse_tags(raw: str) -> list[str]:
    items = normalize_skills(raw, limit=6)
    tags: list[str] = []
    for item in items:
        name = item.strip().lower()
        if not TAG_RE.match(name):
            raise ValueError(f"Тег «{item}» не подходит: 2–30 символов, буквы, цифры, пробел, . + # _ -")
        tags.append(name)
    if not tags:
        raise ValueError("Добавьте хотя бы один тег")
    if len(tags) > 5:
        raise ValueError("Можно указать не больше пяти тегов")
    return tags


def _sync_tags(question_id: int, tags: list[str]) -> None:
    execute("DELETE FROM question_tags WHERE question_id = ?", (question_id,))
    for name in tags:
        row = query("SELECT id FROM tags WHERE name = ?", (name,), one=True)
        tag_id = row["id"] if row else insert("tags", {"name": name, "created_at": utcnow()})
        execute(
            "INSERT OR IGNORE INTO question_tags (question_id, tag_id) VALUES (?, ?)",
            (question_id, tag_id),
        )


def _attach_files(question_id: int | None, answer_id: int | None) -> list[str]:
    files = [f for f in request.files.getlist("files") if f and f.filename]
    if not files:
        return []
    if len(files) > current_app.config["MAX_UPLOAD_FILES"]:
        return [f"Можно приложить не больше {current_app.config['MAX_UPLOAD_FILES']} файлов"]
    saved: list[str] = []
    errors: list[str] = []
    for storage in files:
        try:
            meta = store_upload(storage)
        except ValueError as exc:
            errors.append(f"{storage.filename}: {exc}")
            continue
        saved.append(meta["stored_name"])
        insert(
            "attachments",
            {
                "user_id": current_user()["id"],
                "question_id": question_id,
                "answer_id": answer_id,
                "stored_name": meta["stored_name"],
                "original_name": meta["original_name"],
                "mime": meta["mime"],
                "size": meta["size"],
                "created_at": utcnow(),
            },
        )
    if errors:
        for name in saved:
            (Path(current_app.config["UPLOAD_DIR"]) / name).unlink(missing_ok=True)
        placeholders = ", ".join("?" * len(saved))
        execute(f"DELETE FROM attachments WHERE stored_name IN ({placeholders})", saved)
    return errors


def _delete_attachment_files(rows) -> None:
    directory = Path(current_app.config["UPLOAD_DIR"])
    for row in rows:
        (directory / row["stored_name"]).unlink(missing_ok=True)


def _question_tags(question_id: int) -> list[str]:
    rows = query(
        "SELECT t.name FROM tags t JOIN question_tags qt ON qt.tag_id = t.id "
        "WHERE qt.question_id = ? ORDER BY t.name",
        (question_id,),
    )
    return [r["name"] for r in rows]


# ---------------------------------------------------------------------------
# Лента
# ---------------------------------------------------------------------------
@bp.get("/community")
def index():
    sort = request.args.get("sort", "new")
    if sort not in {"new", "votes", "unanswered"}:
        sort = "new"
    page = request.args.get("page", 1)
    where = ""
    if sort == "unanswered":
        where = "WHERE (SELECT COUNT(*) FROM answers a WHERE a.question_id = q.id) = 0"
    total = scalar(f"SELECT COUNT(*) FROM questions q {where}")
    pagination = paginate(total, page, 12)
    order = "q.created_at DESC"
    if sort == "votes":
        order = "votes DESC, q.created_at DESC"
    rows = query(
        f"""
        SELECT q.*, u.nickname, u.first_name, u.last_name, u.avatar, u.headline,
          (SELECT COUNT(*) FROM answers a WHERE a.question_id = q.id) AS answers_count,
          (SELECT COALESCE(SUM(value), 0) FROM question_votes v WHERE v.question_id = q.id) AS votes,
          (SELECT GROUP_CONCAT(t.name, '||') FROM question_tags qt
              JOIN tags t ON t.id = qt.tag_id WHERE qt.question_id = q.id) AS tag_names
        FROM questions q JOIN users u ON u.id = q.user_id
        {where}
        ORDER BY {order}
        LIMIT ? OFFSET ?
        """,
        (pagination.per_page, pagination.offset),
    )
    tags = query(
        "SELECT t.name, COUNT(qt.question_id) AS total FROM tags t "
        "JOIN question_tags qt ON qt.tag_id = t.id GROUP BY t.id "
        "ORDER BY total DESC, t.name LIMIT 14"
    )
    stats = {
        "questions": scalar("SELECT COUNT(*) FROM questions"),
        "answers": scalar("SELECT COUNT(*) FROM answers"),
        "users": scalar("SELECT COUNT(*) FROM users WHERE is_active = 1"),
    }
    return render_template(
        "community/index.html",
        questions=rows,
        tags=tags,
        pagination=pagination,
        sort=sort,
        stats=stats,
    )


@bp.get("/questions/<int:question_id>")
def question_detail(question_id: int):
    question = query(
        """
        SELECT q.*, u.nickname, u.first_name, u.last_name, u.avatar, u.headline, u.role,
               u.university, u.id AS author_id,
               (SELECT COALESCE(SUM(value), 0) FROM question_votes v WHERE v.question_id = q.id) AS votes
        FROM questions q JOIN users u ON u.id = q.user_id WHERE q.id = ?
        """,
        (question_id,),
        one=True,
    )
    if question is None:
        abort(404)

    viewed = session.get("viewed_questions", [])
    if question_id not in viewed:
        execute("UPDATE questions SET views = views + 1 WHERE id = ?", (question_id,))
        viewed = (viewed + [question_id])[-60:]
        session["viewed_questions"] = viewed

    user = current_user()
    my_vote = 0
    if user:
        row = query(
            "SELECT value FROM question_votes WHERE question_id = ? AND user_id = ?",
            (question_id, user["id"]),
            one=True,
        )
        my_vote = row["value"] if row else 0

    answer_rows = query(
        """
        SELECT a.*, u.nickname, u.first_name, u.last_name, u.avatar, u.headline, u.role,
               COALESCE(SUM(av.value), 0) AS votes,
               COALESCE(MAX(CASE WHEN av.user_id = ? THEN av.value ELSE 0 END), 0) AS my_vote
        FROM answers a JOIN users u ON u.id = a.user_id
        LEFT JOIN answer_votes av ON av.answer_id = a.id
        WHERE a.question_id = ?
        GROUP BY a.id
        ORDER BY a.is_best DESC, votes DESC, a.created_at ASC
        """,
        (user["id"] if user else 0, question_id),
    )
    answers = [dict(r) for r in answer_rows]
    by_parent: dict[int, list] = {}
    roots: list[dict] = []
    for answer in answers:
        if answer["parent_answer_id"]:
            by_parent.setdefault(answer["parent_answer_id"], []).append(answer)
        else:
            roots.append(answer)
    for answer in answers:
        answer["children"] = by_parent.get(answer["id"], [])

    attachments = query(
        "SELECT * FROM attachments WHERE question_id = ? OR answer_id IN "
        "(SELECT id FROM answers WHERE question_id = ?) ORDER BY id",
        (question_id, question_id),
    )
    question_files = [a for a in attachments if a["question_id"] == question_id]
    answer_files: dict[int, list] = {}
    for item in attachments:
        if item["answer_id"]:
            answer_files.setdefault(item["answer_id"], []).append(item)

    related = query(
        """
        SELECT DISTINCT q.id, q.title, q.created_at,
               (SELECT COUNT(*) FROM answers a WHERE a.question_id = q.id) AS answers_count
        FROM questions q JOIN question_tags qt ON qt.question_id = q.id
        WHERE qt.tag_id IN (SELECT tag_id FROM question_tags WHERE question_id = ?)
          AND q.id != ?
        ORDER BY q.created_at DESC LIMIT 5
        """,
        (question_id, question_id),
    )
    tags = _question_tags(question_id)
    can_edit = bool(user and (user["id"] == question["user_id"] or is_admin(user)))
    return render_template(
        "community/question.html",
        question=question,
        answers=roots,
        tags=tags,
        my_vote=my_vote,
        question_files=question_files,
        answer_files=answer_files,
        related=related,
        can_edit=can_edit,
    )


@bp.route("/ask", methods=["GET", "POST"])
@login_required
def ask():
    form = {"title": "", "content": "", "tags": ""}
    if request.method == "POST":
        rate_limit("ask", 10, 3600, by_user=True)
        form["title"] = (request.form.get("title") or "").strip()
        form["content"] = (request.form.get("content") or "").strip()
        form["tags"] = (request.form.get("tags") or "").strip()
        errors: list[str] = []
        if not (10 <= len(form["title"]) <= 140):
            errors.append("Заголовок: от 10 до 140 символов.")
        if not (30 <= len(form["content"]) <= 10000):
            errors.append("Текст вопроса: от 30 до 10 000 символов.")
        tags: list[str] = []
        try:
            tags = _parse_tags(form["tags"])
        except ValueError as exc:
            errors.append(str(exc))
        if errors:
            for error in errors:
                flash(error, "error")
            return render_template("community/form.html", form=form, mode="ask"), 400

        now = utcnow()
        question_id = insert(
            "questions",
            {
                "user_id": current_user()["id"],
                "title": form["title"],
                "content": form["content"],
                "content_html": render_markdown(form["content"]),
                "created_at": now,
                "updated_at": now,
            },
        )
        _sync_tags(question_id, tags)
        upload_errors = _attach_files(question_id, None)
        for error in upload_errors:
            flash(error, "error")
        log_event("question.create", "question", question_id)
        flash("Вопрос опубликован.", "success")
        return redirect(url_for("community.question_detail", question_id=question_id))

    return render_template("community/form.html", form=form, mode="ask")


@bp.route("/questions/<int:question_id>/edit", methods=["GET", "POST"])
@login_required
def edit_question(question_id: int):
    question = query("SELECT * FROM questions WHERE id = ?", (question_id,), one=True)
    if question is None:
        abort(404)
    if question["user_id"] != current_user()["id"] and not is_admin():
        abort(403)

    form = {
        "title": question["title"],
        "content": question["content"],
        "tags": ", ".join(_question_tags(question_id)),
    }
    if request.method == "POST":
        rate_limit("edit", 30, 3600, by_user=True)
        form = {
            "title": (request.form.get("title") or "").strip(),
            "content": (request.form.get("content") or "").strip(),
            "tags": (request.form.get("tags") or "").strip(),
        }
        errors: list[str] = []
        if not (10 <= len(form["title"]) <= 140):
            errors.append("Заголовок: от 10 до 140 символов.")
        if not (30 <= len(form["content"]) <= 10000):
            errors.append("Текст вопроса: от 30 до 10 000 символов.")
        tags: list[str] = []
        try:
            tags = _parse_tags(form["tags"])
        except ValueError as exc:
            errors.append(str(exc))
        if errors:
            for error in errors:
                flash(error, "error")
            return render_template(
                "community/form.html", form=form, mode="edit", question=question
            ), 400
        execute(
            "UPDATE questions SET title = ?, content = ?, content_html = ?, updated_at = ? WHERE id = ?",
            (form["title"], form["content"], render_markdown(form["content"]), utcnow(), question_id),
        )
        _sync_tags(question_id, tags)
        log_event("question.update", "question", question_id)
        flash("Изменения сохранены.", "success")
        return redirect(url_for("community.question_detail", question_id=question_id))

    return render_template("community/form.html", form=form, mode="edit", question=question)


@bp.post("/questions/<int:question_id>/delete")
@login_required
def delete_question(question_id: int):
    question = query("SELECT * FROM questions WHERE id = ?", (question_id,), one=True)
    if question is None:
        abort(404)
    if question["user_id"] != current_user()["id"] and not is_admin():
        abort(403)
    files = query("SELECT stored_name FROM attachments WHERE question_id = ?", (question_id,))
    execute("DELETE FROM questions WHERE id = ?", (question_id,))
    _delete_attachment_files(files)
    log_event("question.delete", "question", question_id)
    flash("Вопрос удалён.", "info")
    return redirect(url_for("community.index"))


@bp.post("/questions/<int:question_id>/vote")
@login_required
def vote_question(question_id: int):
    rate_limit("vote", 120, 3600, by_user=True)
    question = query("SELECT id, user_id FROM questions WHERE id = ?", (question_id,), one=True)
    if question is None:
        abort(404)
    if question["user_id"] == current_user()["id"]:
        flash("Нельзя голосовать за свой вопрос.", "error")
        return redirect(_back())
    value = request.form.get("value", type=int)
    if value not in (1, -1):
        abort(400)
    existing = query(
        "SELECT value FROM question_votes WHERE question_id = ? AND user_id = ?",
        (question_id, current_user()["id"]),
        one=True,
    )
    if existing and existing["value"] == value:
        execute(
            "DELETE FROM question_votes WHERE question_id = ? AND user_id = ?",
            (question_id, current_user()["id"]),
        )
    else:
        execute(
            "INSERT INTO question_votes (user_id, question_id, value, created_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(user_id, question_id) DO UPDATE SET value = excluded.value",
            (current_user()["id"], question_id, value, utcnow()),
        )
    return redirect(_back())


# ---------------------------------------------------------------------------
# Ответы
# ---------------------------------------------------------------------------
@bp.post("/questions/<int:question_id>/answers")
@login_required
def add_answer(question_id: int):
    rate_limit("answer", 20, 3600, by_user=True)
    question = query("SELECT id, user_id FROM questions WHERE id = ?", (question_id,), one=True)
    if question is None:
        abort(404)
    content = (request.form.get("content") or "").strip()
    parent_id = request.form.get("parent_answer_id", type=int)
    if not (20 <= len(content) <= 8000):
        flash("Ответ: от 20 до 8000 символов.", "error")
        return redirect(url_for("community.question_detail", question_id=question_id) + "#answer-form")
    if parent_id:
        parent = query(
            "SELECT id, parent_answer_id FROM answers WHERE id = ? AND question_id = ?",
            (parent_id, question_id),
            one=True,
        )
        if parent is None or parent["parent_answer_id"]:
            parent_id = None
    answer_id = insert(
        "answers",
        {
            "question_id": question_id,
            "user_id": current_user()["id"],
            "parent_answer_id": parent_id,
            "content": content,
            "content_html": render_markdown(content),
            "created_at": utcnow(),
            "updated_at": utcnow(),
        },
    )
    for error in _attach_files(None, answer_id):
        flash(error, "error")
    log_event("answer.create", "answer", answer_id)
    if question["user_id"] != current_user()["id"]:
        notifications.notify(
            question["user_id"],
            "Новый ответ на ваш вопрос",
            body=f"{current_user()['first_name'] or current_user()['nickname']} ответил в обсуждении.",
            url=url_for("community.question_detail", question_id=question_id) + f"#answer-{answer_id}",
            kind="answer",
        )
    flash("Ответ опубликован.", "success")
    return redirect(url_for("community.question_detail", question_id=question_id) + f"#answer-{answer_id}")


@bp.route("/answers/<int:answer_id>/edit", methods=["GET", "POST"])
@login_required
def edit_answer(answer_id: int):
    answer = query("SELECT * FROM answers WHERE id = ?", (answer_id,), one=True)
    if answer is None:
        abort(404)
    if answer["user_id"] != current_user()["id"] and not is_admin():
        abort(403)
    if request.method == "POST":
        content = (request.form.get("content") or "").strip()
        if not (20 <= len(content) <= 8000):
            flash("Ответ: от 20 до 8000 символов.", "error")
            return render_template("community/edit_answer.html", answer=answer, content=content), 400
        execute(
            "UPDATE answers SET content = ?, content_html = ?, updated_at = ? WHERE id = ?",
            (content, render_markdown(content), utcnow(), answer_id),
        )
        log_event("answer.update", "answer", answer_id)
        flash("Ответ обновлён.", "success")
        return redirect(url_for("community.question_detail", question_id=answer["question_id"]) + f"#answer-{answer_id}")
    return render_template("community/edit_answer.html", answer=answer, content=answer["content"])


@bp.post("/answers/<int:answer_id>/delete")
@login_required
def delete_answer(answer_id: int):
    answer = query("SELECT * FROM answers WHERE id = ?", (answer_id,), one=True)
    if answer is None:
        abort(404)
    if answer["user_id"] != current_user()["id"] and not is_admin():
        abort(403)
    files = query(
        "SELECT stored_name FROM attachments WHERE answer_id = ? OR answer_id IN "
        "(SELECT id FROM answers WHERE parent_answer_id = ?)",
        (answer_id, answer_id),
    )
    execute("DELETE FROM answers WHERE id = ?", (answer_id,))
    _delete_attachment_files(files)
    log_event("answer.delete", "answer", answer_id)
    flash("Ответ удалён.", "info")
    return redirect(url_for("community.question_detail", question_id=answer["question_id"]))


@bp.post("/answers/<int:answer_id>/vote")
@login_required
def vote_answer(answer_id: int):
    rate_limit("vote", 120, 3600, by_user=True)
    answer = query("SELECT id, user_id, question_id FROM answers WHERE id = ?", (answer_id,), one=True)
    if answer is None:
        abort(404)
    if answer["user_id"] == current_user()["id"]:
        flash("Нельзя голосовать за свой ответ.", "error")
        return redirect(_back())
    value = request.form.get("value", type=int)
    if value not in (1, -1):
        abort(400)
    existing = query(
        "SELECT value FROM answer_votes WHERE answer_id = ? AND user_id = ?",
        (answer_id, current_user()["id"]),
        one=True,
    )
    if existing and existing["value"] == value:
        execute(
            "DELETE FROM answer_votes WHERE answer_id = ? AND user_id = ?",
            (answer_id, current_user()["id"]),
        )
    else:
        execute(
            "INSERT INTO answer_votes (user_id, answer_id, value, created_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(user_id, answer_id) DO UPDATE SET value = excluded.value",
            (current_user()["id"], answer_id, value, utcnow()),
        )
    return redirect(_back())


@bp.post("/answers/<int:answer_id>/best")
@login_required
def best_answer(answer_id: int):
    answer = query(
        "SELECT a.id, a.question_id, a.is_best, q.user_id AS question_owner "
        "FROM answers a JOIN questions q ON q.id = a.question_id WHERE a.id = ?",
        (answer_id,),
        one=True,
    )
    if answer is None:
        abort(404)
    if answer["question_owner"] != current_user()["id"] and not is_admin():
        abort(403)
    execute("UPDATE answers SET is_best = 0 WHERE question_id = ?", (answer["question_id"],))
    if not answer["is_best"]:
        execute("UPDATE answers SET is_best = 1 WHERE id = ?", (answer_id,))
        author = query("SELECT user_id FROM answers WHERE id = ?", (answer_id,), one=True)
        if author and author["user_id"] != current_user()["id"]:
            notifications.notify(
                author["user_id"],
                "Ваш ответ признан лучшим",
                body="Автор вопроса отметил ваш ответ как лучший.",
                url=url_for("community.question_detail", question_id=answer["question_id"]) + f"#answer-{answer_id}",
                kind="answer",
            )
        flash("Ответ отмечен как лучший.", "success")
    else:
        flash("Отметка лучшего ответа снята.", "info")
    return redirect(url_for("community.question_detail", question_id=answer["question_id"]) + f"#answer-{answer_id}")


@bp.post("/attachments/<int:attachment_id>/delete")
@login_required
def delete_attachment(attachment_id: int):
    row = query("SELECT * FROM attachments WHERE id = ?", (attachment_id,), one=True)
    if row is None:
        abort(404)
    if row["user_id"] != current_user()["id"] and not is_admin():
        abort(403)
    execute("DELETE FROM attachments WHERE id = ?", (attachment_id,))
    _delete_attachment_files([row])
    flash("Файл удалён.", "info")
    return redirect(_back())


# ---------------------------------------------------------------------------
# Теги и поиск
# ---------------------------------------------------------------------------
@bp.get("/tags")
def tags():
    rows = query(
        """
        SELECT t.name, COUNT(qt.question_id) AS total, MAX(q.created_at) AS last_used
        FROM tags t
        LEFT JOIN question_tags qt ON qt.tag_id = t.id
        LEFT JOIN questions q ON q.id = qt.question_id
        GROUP BY t.id ORDER BY total DESC, t.name
        """
    )
    return render_template("community/tags.html", tags=rows)


@bp.get("/tag/<name>")
def tag(name: str):
    tag_row = query("SELECT * FROM tags WHERE name = ?", (name,), one=True)
    if tag_row is None:
        abort(404)
    page = request.args.get("page", 1)
    total = scalar(
        "SELECT COUNT(*) FROM question_tags WHERE tag_id = ?", (tag_row["id"],)
    )
    pagination = paginate(total, page, 12)
    rows = query(
        """
        SELECT q.*, u.nickname, u.first_name, u.last_name, u.avatar,
          (SELECT COUNT(*) FROM answers a WHERE a.question_id = q.id) AS answers_count,
          (SELECT COALESCE(SUM(value), 0) FROM question_votes v WHERE v.question_id = q.id) AS votes
        FROM questions q
        JOIN users u ON u.id = q.user_id
        JOIN question_tags qt ON qt.question_id = q.id
        WHERE qt.tag_id = ?
        ORDER BY q.created_at DESC LIMIT ? OFFSET ?
        """,
        (tag_row["id"], pagination.per_page, pagination.offset),
    )
    return render_template("community/tag.html", tag=tag_row, questions=rows, pagination=pagination)


@bp.get("/search")
def search():
    q = (request.args.get("q") or "").strip()[:120]
    page = request.args.get("page", 1)
    rows: list = []
    pagination = paginate(0, 1, 12)
    if q:
        needle = like_pattern(q)
        total = scalar(
            "SELECT COUNT(*) FROM questions WHERE title LIKE ? ESCAPE '\\' OR content LIKE ? ESCAPE '\\'",
            (needle, needle),
        )
        pagination = paginate(total, page, 12)
        rows = query(
            """
            SELECT q.*, u.nickname, u.first_name, u.last_name, u.avatar,
              (SELECT COUNT(*) FROM answers a WHERE a.question_id = q.id) AS answers_count,
              (SELECT COALESCE(SUM(value), 0) FROM question_votes v WHERE v.question_id = q.id) AS votes
            FROM questions q JOIN users u ON u.id = q.user_id
            WHERE q.title LIKE ? ESCAPE '\\' OR q.content LIKE ? ESCAPE '\\'
            ORDER BY q.created_at DESC LIMIT ? OFFSET ?
            """,
            (needle, needle, pagination.per_page, pagination.offset),
        )
    return render_template("community/search.html", q=q, questions=rows, pagination=pagination)
