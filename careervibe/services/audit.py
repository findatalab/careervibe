"""Журнал действий: кто и что изменил."""
from __future__ import annotations

import json

from flask import has_request_context

from ..auth import current_user
from ..db import execute, utcnow


def log_event(
    action: str,
    entity_type: str = "",
    entity_id: int | None = None,
    meta: dict | str | None = None,
) -> None:
    user = current_user() if has_request_context() else None
    actor_id = user["id"] if user else None
    ip = ""
    if has_request_context():
        from ..security import client_ip

        ip = client_ip()
    if isinstance(meta, dict | list):
        parts = " ".join(f"{key}={value}" for key, value in meta.items()) if isinstance(meta, dict) else json.dumps(meta, ensure_ascii=False)
    else:
        parts = (meta or "").strip()
    payload = f"{parts} ip={ip}".strip()
    execute(
        "INSERT INTO audit_log (actor_id, action, entity_type, entity_id, meta, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (actor_id, action, entity_type, entity_id, payload[:500], utcnow()),
    )
