"""Справочники предметной области: подписи и статусы."""
from __future__ import annotations

EMPLOYMENT = {
    "internship": "Стажировка",
    "junior": "Начальная позиция",
    "part_time": "Подработка",
    "project": "Проектная работа",
}

WORK_MODES = {
    "office": "Офис",
    "remote": "Удалённо",
    "hybrid": "Гибрид",
}

APPLICATION_STATUSES = {
    "new": "Новый",
    "viewed": "Просмотрен",
    "shortlisted": "Шорт-лист",
    "invited": "Приглашение",
    "rejected": "Отказ",
}

APPLICATION_TONES = {
    "new": "info",
    "viewed": "muted",
    "shortlisted": "warning",
    "invited": "success",
    "rejected": "danger",
}

VACANCY_STATUSES = {
    "draft": "Черновик",
    "published": "Опубликована",
    "archived": "В архиве",
}

COMPANY_KINDS = {
    "company": "Компания",
    "university": "Вуз",
}

PLAN_LABELS = {
    "free": "Базовый",
    "start": "Старт",
    "business": "Бизнес",
}

ROLES = {
    "student": "Соискатель",
    "employer": "Работодатель",
    "university": "Вуз",
    "admin": "Администратор",
}
