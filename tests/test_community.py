"""Сообщество: вопросы, ответы, голосование, права."""
from __future__ import annotations

from conftest import login, make_user


def _question(client, title="Как подготовиться к стажировке?", content=None):
    content = content or (
        "Позвали на стажировку в аналитический отдел. Хочу подготовиться к первому "
        "собеседованию: что обычно спрашивают и как лучше рассказать о проектах?"
    )
    return client.post(
        "/ask",
        data={"title": title, "content": content, "tags": "стажировка, аналитика"},
    )


def test_ask_question_creates_page(app, client):
    make_user(app, email="asker@example.com", nickname="asker")
    login(client, "asker@example.com")
    response = _question(client)
    assert response.status_code == 302
    page = client.get(response.headers["Location"])
    assert page.status_code == 200
    assert "стажировку".encode() in page.data


def test_ask_question_validates_lengths(app, client):
    make_user(app, email="asker@example.com", nickname="asker")
    login(client, "asker@example.com")
    response = client.post("/ask", data={"title": "Коротко", "content": "мало", "tags": ""})
    assert response.status_code == 400
    assert "Заголовок".encode() in response.data
    assert "Текст вопроса".encode() in response.data


def test_anonymous_cannot_ask(client):
    assert client.get("/ask").status_code == 302


def test_answer_and_best_mark(app, client):
    author = make_user(app, email="author@example.com", nickname="author")
    make_user(app, email="answerer@example.com", nickname="answerer")
    login(client, "author@example.com")
    question_url = _question(client).headers["Location"]
    question_id = int(question_url.rsplit("/", 1)[-1])
    client.post("/logout")

    login(client, "answerer@example.com")
    response = client.post(
        f"/questions/{question_id}/answers",
        data={"content": "Начните с описания проектов и результатов: что делали, чем закончилось."},
    )
    assert response.status_code == 302
    client.post("/logout")

    login(client, "author@example.com")
    answer_id = _last_answer_id(app)
    response = client.post(f"/answers/{answer_id}/best")
    assert response.status_code == 302
    page = client.get(f"/questions/{question_id}")
    assert "Лучший ответ".encode() in page.data
    assert author


def test_author_can_delete_own_question(app, client):
    make_user(app, email="author@example.com", nickname="author")
    login(client, "author@example.com")
    question_id = int(_question(client).headers["Location"].rsplit("/", 1)[-1])
    response = client.post(f"/questions/{question_id}/delete")
    assert response.status_code == 302
    assert client.get(f"/questions/{question_id}").status_code == 404


def test_other_user_cannot_delete_question(app, client):
    make_user(app, email="author@example.com", nickname="author")
    make_user(app, email="other@example.com", nickname="other")
    login(client, "author@example.com")
    question_id = int(_question(client).headers["Location"].rsplit("/", 1)[-1])
    client.post("/logout")
    login(client, "other@example.com")
    assert client.post(f"/questions/{question_id}/delete").status_code == 403


def test_cannot_vote_for_own_question(app, client):
    make_user(app, email="author@example.com", nickname="author")
    login(client, "author@example.com")
    question_id = int(_question(client).headers["Location"].rsplit("/", 1)[-1])
    response = client.post(f"/questions/{question_id}/vote", data={"value": "1"})
    assert response.status_code == 302
    with app.app_context():
        from careervibe.db import scalar

        assert scalar("SELECT COUNT(*) FROM question_votes WHERE question_id = ?", (question_id,)) == 0


def test_vote_toggles(app, client):
    make_user(app, email="author@example.com", nickname="author")
    make_user(app, email="voter@example.com", nickname="voter")
    login(client, "author@example.com")
    question_id = int(_question(client).headers["Location"].rsplit("/", 1)[-1])
    client.post("/logout")

    login(client, "voter@example.com")
    client.post(f"/questions/{question_id}/vote", data={"value": "1"})
    with app.app_context():
        from careervibe.db import scalar

        assert scalar("SELECT COALESCE(SUM(value), 0) FROM question_votes WHERE question_id = ?", (question_id,)) == 1

    client.post(f"/questions/{question_id}/vote", data={"value": "1"})
    with app.app_context():
        from careervibe.db import scalar

        assert scalar("SELECT COALESCE(SUM(value), 0) FROM question_votes WHERE question_id = ?", (question_id,)) == 0


def test_search_finds_question(app, client):
    make_user(app, email="asker@example.com", nickname="asker")
    login(client, "asker@example.com")
    _question(client, title="Как выбрать стажировку в банке?")
    response = client.get("/search?q=стажировку")
    assert response.status_code == 200
    assert "стажировку".encode() in response.data


def test_search_escapes_wildcards(client):
    response = client.get("/search?q=%25")
    assert response.status_code == 200


def _last_answer_id(app) -> int:
    with app.app_context():
        from careervibe.db import query

        row = query("SELECT id FROM answers ORDER BY id DESC LIMIT 1", one=True)
        return row["id"]
