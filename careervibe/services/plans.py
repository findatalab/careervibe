"""Тарифы и ограничения корпоративных аккаунтов."""
from __future__ import annotations

from flask import current_app

from ..db import scalar

PLANS: dict[str, dict] = {
    "free": {
        "name": "Базовый",
        "price": 0,
        "period": "",
        "vacancies": 1,
        "talent_db": False,
        "contacts": False,
        "boosts": 0,
        "features": [
            "Одна активная вакансия",
            "Страница компании",
            "Отклики и статусы кандидатов",
            "Оценка соответствия резюме",
        ],
    },
    "start": {
        "name": "Старт",
        "price": 4900,
        "period": "в месяц",
        "vacancies": 5,
        "talent_db": True,
        "contacts": True,
        "boosts": 3,
        "features": [
            "Пять активных вакансий",
            "База соискателей с фильтрами",
            "Контакты кандидатов",
            "Три буста вакансий в месяц",
            "Приоритет в выдаче",
        ],
    },
    "business": {
        "name": "Бизнес",
        "price": 14900,
        "period": "в месяц",
        "vacancies": 100,
        "talent_db": True,
        "contacts": True,
        "boosts": 10,
        "features": [
            "Неограниченное число вакансий",
            "Полная база соискателей",
            "Бусты вакансий и профилей",
            "Аналитика откликов",
            "Поддержка в течение дня",
        ],
    },
}


def plan_of(company) -> dict:
    if company is None:
        return PLANS["free"]
    return PLANS.get(company["plan"], PLANS["free"])


def has_talent_db(company) -> bool:
    if current_app.config.get("OPEN_TALENT_DB"):
        return True
    return bool(plan_of(company)["talent_db"]) and _plan_active(company)


def can_see_contacts(company) -> bool:
    return has_talent_db(company) and bool(plan_of(company)["contacts"])


def active_vacancies(company_id: int, exclude: int | None = None) -> int:
    if exclude:
        return scalar(
            "SELECT COUNT(*) FROM vacancies WHERE company_id = ? AND status = 'published' AND id <> ?",
            (company_id, exclude),
        )
    return scalar(
        "SELECT COUNT(*) FROM vacancies WHERE company_id = ? AND status = 'published'",
        (company_id,),
    )


def can_publish(company, exclude: int | None = None) -> bool:
    if company is None:
        return False
    return active_vacancies(company["id"], exclude) < plan_of(company)["vacancies"]


def _plan_active(company) -> bool:
    if company is None:
        return False
    if company["plan"] == "free":
        return True
    from datetime import datetime, timezone

    from ..utils import parse_dt

    until = parse_dt(company["plan_until"])
    return until is not None and until > datetime.now(timezone.utc)
