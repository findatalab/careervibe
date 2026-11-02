"""Бустинг вакансий и анкет соискателей.

Оплата не подключена: в режиме PAYMENTS_MODE=demo буст активируется сразу и
помечается как демонстрационный; в остальных режимах возвращается сообщение о
том, что оплата недоступна. Записи сохраняются в таблице boosts — при
подключении платёжного провайдера статус меняется на paid.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from flask import current_app

from ..db import execute, insert, scalar, utcnow
from ..services.audit import log_event

BOOST_DAYS = 7
PROFILE_BOOST_DAYS = 7
PROFILE_BOOST_COOLDOWN_DAYS = 30


def _future(days: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def payments_enabled() -> bool:
    return (current_app.config.get("PAYMENTS_MODE") or "disabled") == "demo"


def monthly_boosts_used(company_id: int) -> int:
    return scalar(
        "SELECT COUNT(*) FROM boosts WHERE company_id = ? AND subject_type = 'vacancy' "
        "AND created_at > ?",
        (company_id, (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")),
    )


def boost_vacancy(vacancy, company, plan: dict) -> tuple[bool, str]:
    if not payments_enabled():
        return False, "Оплата бустов ещё не подключена. Напишите нам, чтобы обсудить размещение."
    used = monthly_boosts_used(company["id"])
    if used >= plan["boosts"]:
        return False, f"На тарифе «{plan['name']}» доступно бустов в месяц: {plan['boosts']}. Лимит исчерпан."
    execute(
        "UPDATE vacancies SET boosted_until = ? WHERE id = ?",
        (_future(BOOST_DAYS), vacancy["id"]),
    )
    insert(
        "boosts",
        {
            "company_id": company["id"],
            "subject_type": "vacancy",
            "subject_id": vacancy["id"],
            "days": BOOST_DAYS,
            "amount": 0,
            "status": "demo",
            "starts_at": utcnow(),
            "ends_at": _future(BOOST_DAYS),
            "created_at": utcnow(),
        },
    )
    log_event("boost.vacancy", "vacancy", vacancy["id"], {"days": BOOST_DAYS})
    return True, f"Вакансия поднята в выдаче на {BOOST_DAYS} дней."


def boost_profile(user) -> tuple[bool, str]:
    if not payments_enabled():
        return False, "Буст анкеты станет доступен после подключения оплаты."
    since = (datetime.now(timezone.utc) - timedelta(days=PROFILE_BOOST_COOLDOWN_DAYS)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    recent = scalar(
        "SELECT COUNT(*) FROM boosts WHERE user_id = ? AND subject_type = 'profile' AND created_at > ?",
        (user["id"], since),
    )
    if recent:
        return False, f"Буст анкеты можно включать раз в {PROFILE_BOOST_COOLDOWN_DAYS} дней."
    execute("UPDATE users SET boosted_until = ? WHERE id = ?", (_future(PROFILE_BOOST_DAYS), user["id"]))
    insert(
        "boosts",
        {
            "user_id": user["id"],
            "subject_type": "profile",
            "subject_id": user["id"],
            "days": PROFILE_BOOST_DAYS,
            "amount": 0,
            "status": "demo",
            "starts_at": utcnow(),
            "ends_at": _future(PROFILE_BOOST_DAYS),
            "created_at": utcnow(),
        },
    )
    log_event("boost.profile", "user", user["id"], {"days": PROFILE_BOOST_DAYS})
    return True, f"Анкета поднята в базе соискателей на {PROFILE_BOOST_DAYS} дней."


def is_boosted(value: str | None) -> bool:
    if not value:
        return False
    try:
        until = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    return until > datetime.now(timezone.utc)
