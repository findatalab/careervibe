"""Оценка соответствия резюме и вакансии.

По умолчанию работает прозрачный расчёт по критериям (heuristic): он не
обращается к внешним сервисам и объясняет каждый балл. Если заданы
LLM_PROVIDER=openai, LLM_BASE_URL, LLM_API_KEY и LLM_MODEL, оценка строится
через OpenAI-совместимый endpoint; при ошибке происходит откат к расчёту.
"""
from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field

from flask import current_app

from ..security import safe_outbound_url

log = logging.getLogger(__name__)

WEIGHTS = {"skills": 45, "experience": 25, "education": 15, "format": 10, "motivation": 5}


@dataclass
class MatchResult:
    score: int
    verdict: str
    summary: str
    rubric: dict[str, int] = field(default_factory=dict)
    strengths: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    provider: str = "heuristic"

    def to_dict(self) -> dict:
        return asdict(self)


def provider_name() -> str:
    provider = (current_app.config.get("LLM_PROVIDER") or "heuristic").lower()
    if provider in {"openai", "llm", "compatible"} and current_app.config.get("LLM_BASE_URL"):
        return "llm"
    return "heuristic"


def evaluate(user, vacancy, resume=None, cover_letter: str = "") -> MatchResult:
    if provider_name() == "llm":
        try:
            return _evaluate_llm(user, vacancy, resume, cover_letter)
        except Exception as exc:  # noqa: BLE001 — любой сбой не должен ломать отклик
            log.warning("LLM assessment failed, fallback to heuristic: %s", exc)
    return _evaluate_heuristic(user, vacancy, resume, cover_letter)


# ---------------------------------------------------------------------------
# Эвристика
# ---------------------------------------------------------------------------
def _skills(raw: str) -> list[str]:
    return [s.strip().lower() for s in re.split(r"[,;\n]", raw or "") if s.strip()]


def _evaluate_heuristic(user, vacancy, resume, cover_letter: str) -> MatchResult:
    vacancy_skills = _skills(vacancy["skills"])
    resume_skills = _skills((resume["skills"] if resume else "") or user["skills"])
    overlap = [s for s in vacancy_skills if s in resume_skills]
    missing = [s for s in vacancy_skills if s not in resume_skills]

    if vacancy_skills:
        skills_score = round(WEIGHTS["skills"] * len(overlap) / len(vacancy_skills))
    else:
        skills_score = round(WEIGHTS["skills"] * 0.7)

    experience_text = (resume["experience"] if resume else "") or ""
    years = [int(n) for n in re.findall(r"(\d+)\s*(?:год|года|лет)", experience_text.lower())]
    if years and max(years) >= 1:
        experience_score = min(WEIGHTS["experience"], 14 + min(max(years), 3) * 4)
    elif len(experience_text) >= 200:
        experience_score = 20
    elif len(experience_text) >= 60:
        experience_score = 12
    elif experience_text.strip():
        experience_score = 6
    else:
        experience_score = 0

    education_score = 0
    if (user["university"] or "").strip():
        education_score += 10
    if (user["faculty"] or "").strip():
        education_score += 3
    if user["graduation_year"]:
        education_score += 2
    education_score = min(education_score, WEIGHTS["education"])

    city = (vacancy["city"] or "").strip().lower()
    user_city = (user["city"] or "").strip().lower()
    if vacancy["work_mode"] == "remote" or city and user_city and (city in user_city or user_city in city):
        format_score = WEIGHTS["format"]
    elif not city or not user_city:
        format_score = 6
    else:
        format_score = 2

    letter_len = len((cover_letter or "").strip())
    motivation = 5 if letter_len >= 200 else 3 if letter_len >= 80 else 1 if letter_len else 0

    rubric = {
        "skills": skills_score,
        "experience": experience_score,
        "education": education_score,
        "format": format_score,
        "motivation": motivation,
    }
    score = max(0, min(100, sum(rubric.values())))
    verdict = _verdict(score)

    strengths: list[str] = []
    if overlap:
        strengths.append("Совпадают навыки: " + ", ".join(overlap[:6]))
    if experience_text.strip():
        strengths.append("Есть описание опыта или проектов")
    if education_score >= 10:
        strengths.append("Заполнено образование")
    if format_score == WEIGHTS["format"]:
        strengths.append("Город и формат работы подходят")
    if motivation >= 3:
        strengths.append("Сопроводительное письмо раскрывает мотивацию")

    gaps: list[str] = []
    if missing:
        gaps.append("В резюме не отмечены навыки: " + ", ".join(missing[:6]))
    if not experience_text.strip():
        gaps.append("Не описан опыт: проекты, стажировки, учебные работы")
    if education_score < 10:
        gaps.append("Не указан вуз или направление подготовки")
    if format_score <= 2:
        gaps.append("Вакансия в другом городе без удалённого формата")

    summary = _summary(score, len(overlap), len(vacancy_skills), bool(experience_text.strip()))
    return MatchResult(
        score=score,
        verdict=verdict,
        summary=summary,
        rubric=rubric,
        strengths=strengths,
        gaps=gaps,
        provider="heuristic",
    )


def _verdict(score: int) -> str:
    if score >= 75:
        return "Высокое соответствие"
    if score >= 50:
        return "Среднее соответствие"
    if score >= 25:
        return "Частичное соответствие"
    return "Низкое соответствие"


def _summary(score: int, matched: int, total: int, has_experience: bool) -> str:
    parts = [f"Итоговая оценка — {score} из 100."]
    if total:
        parts.append(f"Совпало навыков: {matched} из {total}.")
    parts.append("Опыт описан." if has_experience else "Опыт не описан.")
    return " ".join(parts)


# ---------------------------------------------------------------------------
# LLM (OpenAI-совместимый endpoint)
# ---------------------------------------------------------------------------
LLM_PROMPT = """Ты — ассистент карьерного центра вуза. Оцени соответствие резюме
студента или начинающего специалиста требованиям вакансии.

Верни строго JSON без пояснений:
{{"score": 0-100, "verdict": "краткий вывод", "summary": "2-3 предложения",
"rubric": {{"skills": 0-45, "experience": 0-25, "education": 0-15, "format": 0-10, "motivation": 0-5}},
"strengths": ["..."], "gaps": ["..."]}}

ВАКАНСИЯ
Название: {title}
Город: {city}
Формат: {work_mode}
Требования: {requirements}
Навыки: {skills}

КАНДИДАТ
Вуз: {university}
Направление: {faculty}
Город: {city_user}
Навыки: {skills_user}
Резюме: {resume}
Сопроводительное письмо: {letter}
"""


def _evaluate_llm(user, vacancy, resume, cover_letter: str) -> MatchResult:
    prompt = LLM_PROMPT.format(
        title=vacancy["title"],
        city=vacancy["city"] or "не указан",
        work_mode=vacancy["work_mode"],
        requirements=(vacancy["requirements"] or "")[:3000],
        skills=vacancy["skills"] or "",
        university=user["university"] or "не указан",
        faculty=user["faculty"] or "не указано",
        city_user=user["city"] or "не указан",
        skills_user=(resume["skills"] if resume else user["skills"]) or "",
        resume=((resume["summary"] or "") + "\n" + (resume["experience"] or ""))[:4000]
        if resume
        else "не заполнено",
        letter=(cover_letter or "")[:1500],
    )
    payload = {
        "model": current_app.config["LLM_MODEL"],
        "messages": [
            {"role": "system", "content": "Отвечай только валидным JSON на русском языке."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
    }
    base_url = safe_outbound_url(current_app.config["LLM_BASE_URL"].rstrip("/"))
    request = urllib.request.Request(
        base_url + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {current_app.config['LLM_API_KEY']}",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=current_app.config["LLM_TIMEOUT"]) as response:
        body = json.loads(response.read().decode("utf-8"))
    content = body["choices"][0]["message"]["content"]
    start, end = content.find("{"), content.rfind("}")
    if start < 0 or end < 0:
        raise ValueError("LLM вернул не JSON")
    data = json.loads(content[start : end + 1])
    score = max(0, min(100, int(data.get("score", 0))))
    rubric = data.get("rubric") or {}
    rubric = {
        key: max(0, min(weight, int(rubric.get(key, 0) or 0))) for key, weight in WEIGHTS.items()
    }
    return MatchResult(
        score=score,
        verdict=str(data.get("verdict") or _verdict(score))[:120],
        summary=str(data.get("summary") or "")[:800],
        rubric=rubric,
        strengths=[str(s)[:160] for s in (data.get("strengths") or [])][:6],
        gaps=[str(s)[:160] for s in (data.get("gaps") or [])][:6],
        provider="llm",
    )
