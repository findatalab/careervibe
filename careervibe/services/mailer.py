"""Почта: подтверждение адреса и восстановление пароля.

Отправка абстрагирована от реализации:

* ``console`` — письмо печатается в лог (локальная разработка, ссылка видна сразу);
* ``memory`` — письмо складывается в ``app.extensions["mail_outbox"]`` (тесты);
* ``smtp`` — реальная отправка через SMTP-релей провайдера;
* ``disabled`` — отправка выключена.

Ошибка отправки не ломает запрос: функция возвращает ``False`` и пишет в лог.
"""
from __future__ import annotations

import contextlib
import hashlib
import logging
import secrets
import smtplib
import ssl
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from flask import current_app, has_request_context, render_template, url_for

from ..db import execute, insert, query, utcnow

log = logging.getLogger(__name__)

#: срок жизни ссылки в часах по типу письма
TOKEN_TTL_HOURS = {"verify": 48, "reset": 2}


@dataclass(frozen=True)
class Mail:
    """Готовое письмо: только текст, без HTML-вёрстки."""

    to: str
    subject: str
    text: str


def _outbox() -> list[Mail]:
    return current_app.extensions.setdefault("mail_outbox", [])


def outbox() -> list[Mail]:
    """Письма, отправленные в режиме ``memory`` (для тестов и отладки)."""
    return list(_outbox())


def _send_smtp(mail: Mail) -> None:
    config = current_app.config
    message = EmailMessage()
    message["Subject"] = mail.subject
    message["From"] = formataddr((config["MAIL_FROM_NAME"], config["MAIL_FROM"]))
    message["To"] = mail.to
    if config.get("MAIL_REPLY_TO"):
        message["Reply-To"] = config["MAIL_REPLY_TO"]
    message["Date"] = formatdate(localtime=False)
    message["Message-ID"] = make_msgid(domain=config["MAIL_FROM"].split("@")[-1])
    message.set_content(mail.text)

    host = config["MAIL_HOST"]
    port = int(config["MAIL_PORT"])
    timeout = int(config.get("MAIL_TIMEOUT") or 15)
    context = ssl.create_default_context()

    if config.get("MAIL_USE_SSL"):
        client: smtplib.SMTP = smtplib.SMTP_SSL(host, port, timeout=timeout, context=context)
    else:
        client = smtplib.SMTP(host, port, timeout=timeout)

    try:
        client.ehlo()
        if config.get("MAIL_USE_TLS") and not config.get("MAIL_USE_SSL"):
            client.starttls(context=context)
            client.ehlo()
        if config.get("MAIL_USERNAME"):
            client.login(config["MAIL_USERNAME"], config["MAIL_PASSWORD"])
        client.send_message(message)
    finally:
        with contextlib.suppress(smtplib.SMTPException):  # соединение уже закрыто
            client.quit()


def send(mail: Mail) -> bool:
    """Отправляет письмо выбранным способом. Возвращает признак успеха."""
    backend = (current_app.config.get("MAIL_BACKEND") or "console").lower()

    if backend == "disabled":
        log.info("Почта выключена, письмо не отправлено: %s", mail.subject)
        return False

    if backend == "memory":
        _outbox().append(mail)
        return True

    if backend == "console":
        print(f"\n[mail] to={mail.to} subject={mail.subject}\n{mail.text}\n", flush=True)
        return True

    if backend == "smtp":
        try:
            _send_smtp(mail)
        except (OSError, smtplib.SMTPException) as error:
            log.error("Не удалось отправить письмо на %s: %s", mail.to, error)
            return False
        return True

    log.warning("Неизвестный MAIL_BACKEND=%s, письмо не отправлено", backend)
    return False


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_token(user_id: int, kind: str, ttl_hours: int | None = None) -> str:
    """Создаёт одноразовый токен и возвращает его в открытом виде."""
    hours = ttl_hours or TOKEN_TTL_HOURS.get(kind, 24)
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    expires = (now + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    insert(
        "email_tokens",
        {
            "user_id": user_id,
            "kind": kind,
            "token_hash": _hash(token),
            "expires_at": expires,
            "created_at": utcnow(),
        },
    )
    return token


def consume_token(token: str, kind: str) -> int | None:
    """Проверяет токен, помечает использованным и возвращает id пользователя."""
    if not token or len(token) > 200:
        return None
    row = query(
        "SELECT * FROM email_tokens WHERE token_hash = ? AND kind = ? AND used_at IS NULL",
        (_hash(token), kind),
        one=True,
    )
    if row is None or row["expires_at"] <= utcnow():
        return None
    execute("UPDATE email_tokens SET used_at = ? WHERE id = ?", (utcnow(), row["id"]))
    return row["user_id"]


def peek_token(token: str, kind: str):
    """Возвращает данные токена, не помечая его использованным (для GET-страницы)."""
    if not token or len(token) > 200:
        return None
    return query(
        "SELECT t.*, u.email AS email FROM email_tokens t"
        " JOIN users u ON u.id = t.user_id"
        " WHERE t.token_hash = ? AND t.kind = ? AND t.used_at IS NULL AND t.expires_at > ?",
        (_hash(token), kind, utcnow()),
        one=True,
    )


def _link(endpoint: str, **values) -> str:
    """Абсолютная ссылка на SITE_URL: работает и вне запроса (CLI, задачи)."""
    if has_request_context():
        path = url_for(endpoint, **values)
    else:
        with current_app.test_request_context("/"):
            path = url_for(endpoint, **values)
    base = (current_app.config.get("SITE_URL") or "").rstrip("/")
    return f"{base}{path}" if base else path


def send_verification(user) -> bool:
    token = issue_token(user["id"], "verify")
    link = _link("auth.verify_email", token=token)
    body = render_template(
        "email/verify.txt",
        user=user,
        link=link,
        site_name=current_app.config["SITE_NAME"],
        site_url=current_app.config["SITE_URL"],
        hours=TOKEN_TTL_HOURS["verify"],
    )
    return send(Mail(to=user["email"], subject="Подтвердите почту — CareerVibe", text=body))


def send_password_reset(user) -> bool:
    token = issue_token(user["id"], "reset")
    link = _link("auth.reset_password", token=token)
    body = render_template(
        "email/reset.txt",
        user=user,
        link=link,
        site_name=current_app.config["SITE_NAME"],
        site_url=current_app.config["SITE_URL"],
        hours=TOKEN_TTL_HOURS["reset"],
    )
    return send(Mail(to=user["email"], subject="Восстановление пароля — CareerVibe", text=body))
