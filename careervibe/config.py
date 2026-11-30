"""Конфигурация приложения.

Все значения читаются из переменных окружения. В production обязателен
SECRET_KEY: приложение не запустится со значением по умолчанию.
"""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

try:  # локальная разработка: переменные из .env, в production — EnvironmentFile
    from dotenv import load_dotenv

    load_dotenv(BASE_DIR / ".env")
except ImportError:  # pragma: no cover - dotenv необязателен
    pass


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, ""))
    except (TypeError, ValueError):
        return default


class Config:
    # --- Основное ---------------------------------------------------------
    SECRET_KEY = os.environ.get("SECRET_KEY")
    ENV = os.environ.get("FLASK_ENV", "production")
    DEBUG = env_bool("FLASK_DEBUG", False)

    DATABASE = os.environ.get("DATABASE_PATH", str(BASE_DIR / "instance" / "careervibe.db"))
    UPLOAD_DIR = os.environ.get("UPLOAD_DIR", str(BASE_DIR / "instance" / "uploads"))
    MAX_CONTENT_LENGTH = env_int("MAX_UPLOAD_MB", 8) * 1024 * 1024

    # --- Сессии и cookies -------------------------------------------------
    SESSION_COOKIE_NAME = "cv_session"
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = env_bool("SESSION_COOKIE_SECURE", False)
    PERMANENT_SESSION_LIFETIME = 60 * 60 * 24 * 14
    SESSION_REFRESH_EACH_REQUEST = False
    REMEMBER_COOKIE_DURATION = 60 * 60 * 24 * 14

    # --- Безопасность -----------------------------------------------------
    CSRF_ENABLED = True
    RATELIMIT_ENABLED = env_bool("RATELIMIT_ENABLED", True)
    TRUST_PROXY = env_bool("TRUST_PROXY", False)
    HSTS_ENABLED = env_bool("HSTS_ENABLED", False)
    #: скрытое поле и минимальное время заполнения формы (защита от ботов)
    FORM_GUARD_ENABLED = env_bool("FORM_GUARD_ENABLED", True)

    # --- Загрузки ---------------------------------------------------------
    MAX_UPLOAD_FILES = 5
    MAX_IMAGE_MB = 3
    ALLOWED_ATTACHMENT_EXT = {"png", "jpg", "jpeg", "gif", "webp", "pdf", "txt", "md", "zip"}
    ALLOWED_IMAGE_EXT = {"png", "jpg", "jpeg", "gif", "webp"}

    # --- Продукт ----------------------------------------------------------
    SITE_NAME = "CareerVibe"
    SITE_URL = os.environ.get("SITE_URL", "https://careervibe.ru")
    CONTACT_EMAIL = os.environ.get("CONTACT_EMAIL", "hello@careervibe.ru")
    SUPPORT_TELEGRAM = os.environ.get("SUPPORT_TELEGRAM", "")
    #: demo — оплата имитируется с явной пометкой; live — подключён провайдер;
    #: disabled — платные функции скрыты в интерфейсе.
    PAYMENTS_MODE = os.environ.get("PAYMENTS_MODE", "disabled")
    #: свободный доступ к базе соискателей для всех работодателей (для тестов)
    OPEN_TALENT_DB = env_bool("OPEN_TALENT_DB", False)

    # --- Почта ------------------------------------------------------------
    #: console — письма печатаются в лог (разработка); smtp — реальная отправка;
    #: memory — складывать в память (тесты); disabled — не отправлять.
    MAIL_BACKEND = os.environ.get("MAIL_BACKEND", "console")
    MAIL_HOST = os.environ.get("MAIL_HOST", "")
    MAIL_PORT = env_int("MAIL_PORT", 587)
    MAIL_USERNAME = os.environ.get("MAIL_USERNAME", "")
    MAIL_PASSWORD = os.environ.get("MAIL_PASSWORD", "")
    MAIL_USE_TLS = env_bool("MAIL_USE_TLS", True)
    MAIL_USE_SSL = env_bool("MAIL_USE_SSL", False)
    MAIL_TIMEOUT = env_int("MAIL_TIMEOUT", 15)
    MAIL_FROM = os.environ.get("MAIL_FROM", "no-reply@careervibe.ru")
    MAIL_FROM_NAME = os.environ.get("MAIL_FROM_NAME", "CareerVibe")
    MAIL_REPLY_TO = os.environ.get("MAIL_REPLY_TO", CONTACT_EMAIL)

    # --- LLM-оценка -------------------------------------------------------
    #: heuristic — прозрачный расчёт по критериям (по умолчанию);
    #: openai — любой OpenAI-совместимый endpoint.
    LLM_PROVIDER = os.environ.get("LLM_PROVIDER", "heuristic")
    LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "")
    LLM_API_KEY = os.environ.get("LLM_API_KEY", "")
    LLM_MODEL = os.environ.get("LLM_MODEL", "")
    LLM_TIMEOUT = env_int("LLM_TIMEOUT", 20)

    # --- Вход через ФА ID --------------------------------------------------
    FA_SSO_ENABLED = env_bool("FA_SSO_ENABLED", False)
    FA_SSO_CLIENT_ID = os.environ.get("FA_SSO_CLIENT_ID", "")
    FA_SSO_CLIENT_SECRET = os.environ.get("FA_SSO_CLIENT_SECRET", "")
    FA_SSO_AUTHORIZE_URL = os.environ.get("FA_SSO_AUTHORIZE_URL", "")
    FA_SSO_TOKEN_URL = os.environ.get("FA_SSO_TOKEN_URL", "")
    FA_SSO_USERINFO_URL = os.environ.get("FA_SSO_USERINFO_URL", "")
    FA_SSO_SCOPE = os.environ.get("FA_SSO_SCOPE", "openid profile email")

    # --- Прочее -----------------------------------------------------------
    LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO")
    ITEMS_PER_PAGE = 12


class TestConfig(Config):
    TESTING = True
    DEBUG = True
    SECRET_KEY = "test-secret-key-not-for-production"
    CSRF_ENABLED = False
    RATELIMIT_ENABLED = False
    PAYMENTS_MODE = "demo"
    MAIL_BACKEND = "memory"
    MAIL_FROM = "no-reply@test.local"
    WTF_CSRF_ENABLED = False
    FORM_GUARD_ENABLED = False
