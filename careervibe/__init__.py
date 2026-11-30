"""CareerVibe — карьерная платформа для студентов и начинающих специалистов."""
from __future__ import annotations

import logging
import secrets
import uuid
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, g, render_template, request, url_for
from werkzeug.middleware.proxy_fix import ProxyFix

from . import auth, db, security
from .config import Config
from .domain import (
    APPLICATION_STATUSES,
    APPLICATION_TONES,
    COMPANY_KINDS,
    EMPLOYMENT,
    PLAN_LABELS,
    ROLES,
    VACANCY_STATUSES,
    WORK_MODES,
)
from .icons import icon
from .utils import (
    display_name,
    format_date,
    format_money,
    initials,
    markdown_filter,
    plural,
    salary_range,
    timeago,
    truncate,
)

__version__ = "2.0.0"


def create_app(config_object=None) -> Flask:
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_object(Config)
    if config_object is not None:
        if isinstance(config_object, dict):
            app.config.update(config_object)
        else:
            app.config.from_object(config_object)

    if app.config.get("TRUST_PROXY"):
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    _configure_secret(app)
    _configure_logging(app)
    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    Path(app.config["UPLOAD_DIR"]).mkdir(parents=True, exist_ok=True)

    db.init_app(app)
    security.init_app(app)
    auth.init_app(app)

    _register_blueprints(app)
    _register_jinja(app)
    _register_errors(app)
    _register_request_context(app)

    return app


def _configure_secret(app: Flask) -> None:
    if app.config.get("SECRET_KEY"):
        return
    if app.config.get("TESTING") or app.config.get("DEBUG"):
        app.config["SECRET_KEY"] = "dev-" + secrets.token_hex(16)
        app.logger.warning("SECRET_KEY не задан — используется временный ключ разработки")
        return
    raise RuntimeError(
        "SECRET_KEY не задан. Укажите переменную окружения SECRET_KEY "
        "(например, в /etc/careervibe/careervibe.env)."
    )


def _configure_logging(app: Flask) -> None:
    level = getattr(logging, str(app.config.get("LOG_LEVEL", "INFO")).upper(), logging.INFO)
    if not app.logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s"))
        app.logger.addHandler(handler)
    app.logger.setLevel(level)


def _register_blueprints(app: Flask) -> None:
    from .blueprints import admin, assessment, community, employer, jobs, profiles, public, sso
    from .blueprints import auth as auth_bp

    app.register_blueprint(public.bp)
    app.register_blueprint(auth_bp.bp)
    app.register_blueprint(community.bp)
    app.register_blueprint(jobs.bp)
    app.register_blueprint(profiles.bp)
    app.register_blueprint(employer.bp)
    app.register_blueprint(assessment.bp)
    app.register_blueprint(admin.bp)
    app.register_blueprint(sso.bp)


def _asset_url(app: Flask, filename: str) -> str:
    """Ссылка на статику с версией: после обновления браузер не держит старый файл."""
    path = Path(app.static_folder or "") / filename
    try:
        version = str(int(path.stat().st_mtime))
    except OSError:
        version = app.config.get("VERSION", "2")
    return url_for("static", filename=filename, v=version)


def _register_jinja(app: Flask) -> None:
    app.jinja_env.trim_blocks = True
    app.jinja_env.lstrip_blocks = True
    app.jinja_env.globals.update(
        icon=icon,
        asset=lambda filename: _asset_url(app, filename),
        csrf_token=security.csrf_token,
        form_token=security.form_token,
        site_name=app.config["SITE_NAME"],
        current_year=datetime.now(timezone.utc).year,
        EMPLOYMENT=EMPLOYMENT,
        WORK_MODES=WORK_MODES,
        APPLICATION_STATUSES=APPLICATION_STATUSES,
        APPLICATION_TONES=APPLICATION_TONES,
        VACANCY_STATUSES=VACANCY_STATUSES,
        COMPANY_KINDS=COMPANY_KINDS,
        PLAN_LABELS=PLAN_LABELS,
        ROLES=ROLES,
    )
    app.jinja_env.filters.update(
        markdown=markdown_filter,
        timeago=timeago,
        date=format_date,
        money=format_money,
        initials=initials,
        display_name=display_name,
        salary=salary_range,
        plural=plural,
        truncate=truncate,
        plain=lambda value: str(value or ""),
    )

    @app.context_processor
    def inject_globals():
        from .services import notifications as _notifications

        user = auth.current_user()
        return {
            "current_user": user,
            "unread_notifications": _notifications.unread_count(user["id"]) if user else 0,
            "payments_mode": app.config.get("PAYMENTS_MODE", "disabled"),
            "sso_enabled": app.config.get("FA_SSO_ENABLED", False),
            "contact_email": app.config.get("CONTACT_EMAIL", ""),
            "support_telegram": app.config.get("SUPPORT_TELEGRAM", ""),
        }


def _register_errors(app: Flask) -> None:
    messages = {
        400: ("Некорректный запрос", "Форма устарела или содержит неверные данные. Обновите страницу и попробуйте снова."),
        403: ("Доступ запрещён", "У вашей учётной записи нет прав на эту страницу."),
        404: ("Страница не найдена", "Возможно, ссылка устарела или страница была удалена."),
        405: ("Метод не поддерживается", "Этот адрес не принимает такие запросы."),
        413: ("Файл слишком большой", "Максимальный размер загружаемого файла — 8 МБ."),
        429: ("Слишком много запросов", "Подождите несколько минут и попробуйте снова."),
        500: ("Внутренняя ошибка", "Мы уже знаем о проблеме. Попробуйте обновить страницу позже."),
    }

    def handler(error):
        code = getattr(error, "code", 500) or 500
        title, message = messages.get(code, ("Ошибка", "Что-то пошло не так."))
        description = getattr(error, "description", "")
        if code == 400 and description:
            message = description
        if code == 404:
            message = "Возможно, ссылка устарела или страница была удалена."
        if code >= 500:
            app.logger.error("request_id=%s path=%s error=%s", g.get("request_id"), request.path, error)
        return (
            render_template(
                "errors/error.html",
                code=code,
                title=title,
                message=message,
                request_id=g.get("request_id", ""),
            ),
            code,
        )

    for code in messages:
        app.register_error_handler(code, handler)
    app.register_error_handler(Exception, handler)


def _register_request_context(app: Flask) -> None:
    @app.before_request
    def assign_request_id():
        g.request_id = uuid.uuid4().hex[:12]

    @app.after_request
    def set_request_id(response):
        response.headers.setdefault("X-Request-ID", g.get("request_id", ""))
        return response

    @app.get("/healthz")
    def healthz():
        db.scalar("SELECT 1")
        return {"status": "ok", "version": __version__}
