"""Безопасность: CSRF, заголовки, лимиты запросов, валидация загрузок."""
from __future__ import annotations

import re
import secrets
import threading
import time
from collections import deque
from pathlib import Path

from flask import abort, current_app, request, session

# ---------------------------------------------------------------------------
# CSRF
# ---------------------------------------------------------------------------
CSRF_SESSION_KEY = "_csrf_token"
CSRF_FIELD = "csrf_token"
CSRF_HEADER = "X-CSRF-Token"
CSRF_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def csrf_token() -> str:
    token = session.get(CSRF_SESSION_KEY)
    if not token:
        token = secrets.token_urlsafe(32)
        session[CSRF_SESSION_KEY] = token
    return token


def validate_csrf() -> bool:
    expected = session.get(CSRF_SESSION_KEY, "")
    supplied = request.form.get(CSRF_FIELD) or request.headers.get(CSRF_HEADER, "")
    return bool(expected) and bool(supplied) and secrets.compare_digest(expected, supplied)


def _csrf_protect():
    if not current_app.config.get("CSRF_ENABLED", True):
        return None
    if request.method in CSRF_METHODS and not validate_csrf():
        abort(400, description="CSRF-токен отсутствует или устарел")
    return None


# ---------------------------------------------------------------------------
# HTTP-заголовки
# ---------------------------------------------------------------------------
def security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; "
        "img-src 'self' data:; "
        "style-src 'self' 'unsafe-inline'; "
        "script-src 'self'; "
        "font-src 'self'; "
        "connect-src 'self'; "
        "form-action 'self'; "
        "base-uri 'self'; "
        "frame-ancestors 'none'",
    )
    if current_app.config.get("HSTS_ENABLED"):
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )
    if request.path.startswith(("/profile", "/settings", "/dashboard", "/applicants", "/admin")):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


# ---------------------------------------------------------------------------
# Ограничитель частоты запросов (in-memory, на процесс)
# ---------------------------------------------------------------------------
class RateLimiter:
    """Простой скользящий лимит. Для нескольких воркеров лимит общий на процесс.

    Этого достаточно для защиты от подбора пароля и спама; при росте нагрузки
    выносится в Redis (см. docs/ARCHITECTURE.md).
    """

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, window: int) -> bool:
        """Возвращает True, если запрос разрешён."""
        if not current_app.config.get("RATELIMIT_ENABLED", True):
            return True
        now = time.monotonic()
        with self._lock:
            bucket = self._hits.setdefault(key, deque())
            while bucket and now - bucket[0] > window:
                bucket.popleft()
            if len(bucket) >= limit:
                return False
            bucket.append(now)
            if len(self._hits) > 20_000:
                self._prune(now)
            return True

    def reset(self, key: str) -> None:
        with self._lock:
            self._hits.pop(key, None)

    def _prune(self, now: float) -> None:
        stale = [k for k, v in self._hits.items() if not v or now - v[-1] > 3600]
        for key in stale:
            self._hits.pop(key, None)


limiter = RateLimiter()


def client_ip() -> str:
    if current_app.config.get("TRUST_PROXY"):
        forwarded = request.headers.get("X-Forwarded-For", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.remote_addr or "0.0.0.0"


def rate_limit(bucket: str, limit: int, window: int, *, by_user: bool = False) -> None:
    from .auth import current_user

    subject = str(current_user()["id"]) if by_user and current_user() else client_ip()
    if not limiter.hit(f"{bucket}:{subject}", limit, window):
        abort(429, description="Слишком много запросов. Попробуйте позже.")


# ---------------------------------------------------------------------------
# Файлы
# ---------------------------------------------------------------------------
_SAFE_EXT = re.compile(r"^[a-z0-9]{1,8}$")


def file_extension(filename: str) -> str:
    return Path(filename or "").suffix.lower().lstrip(".")


_MAGIC = {
    b"\x89PNG\r\n\x1a\n": "png",
    b"\xff\xd8\xff": "jpg",
    b"GIF87a": "gif",
    b"GIF89a": "gif",
    b"%PDF-": "pdf",
    b"PK\x03\x04": "zip",
}


def sniff_type(head: bytes) -> str:
    for magic, kind in _MAGIC.items():
        if head.startswith(magic):
            return kind
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return ""


def validate_upload(storage, *, images_only: bool = False) -> tuple[str, str]:
    """Проверяет файл по расширению и сигнатуре. Возвращает (ext, mime)."""
    filename = storage.filename or ""
    ext = file_extension(filename)
    allowed = (
        current_app.config["ALLOWED_IMAGE_EXT"]
        if images_only
        else current_app.config["ALLOWED_ATTACHMENT_EXT"]
    )
    if not ext or not _SAFE_EXT.match(ext) or ext not in allowed:
        raise ValueError("Недопустимый формат файла")

    head = storage.stream.read(2048)
    storage.stream.seek(0)
    detected = sniff_type(head)
    if ext in {"jpg", "jpeg"}:
        ext = "jpg"
    if ext in {"txt", "md"}:
        return ext, "text/plain"
    if detected != ext:
        raise ValueError("Содержимое файла не соответствует расширению")
    mime = {
        "png": "image/png",
        "jpg": "image/jpeg",
        "gif": "image/gif",
        "webp": "image/webp",
        "pdf": "application/pdf",
        "zip": "application/zip",
    }[ext]
    return ext, mime


def store_upload(storage, *, images_only: bool = False) -> dict:
    """Сохраняет файл в instance/uploads со случайным именем."""
    ext, mime = validate_upload(storage, images_only=images_only)
    upload_dir = Path(current_app.config["UPLOAD_DIR"])
    upload_dir.mkdir(parents=True, exist_ok=True)
    stored_name = f"{secrets.token_hex(16)}.{ext}"
    target = upload_dir / stored_name
    storage.save(target)
    size = target.stat().st_size
    if size == 0:
        target.unlink(missing_ok=True)
        raise ValueError("Пустой файл")
    return {
        "stored_name": stored_name,
        "original_name": Path(storage.filename).name[:255],
        "mime": mime,
        "size": size,
    }


def safe_next(target: str | None, fallback: str = "/") -> str:
    """Разрешает только локальные пути — защита от open redirect."""
    if not target or not target.startswith("/") or target.startswith("//"):
        return fallback
    if "\\" in target or "\n" in target or "\r" in target:
        return fallback
    return target


def init_app(app) -> None:
    app.before_request(_csrf_protect)
    app.after_request(security_headers)
