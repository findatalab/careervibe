"""Общие помощники: markdown, форматирование, валидация, пагинация."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone

import bleach
import markdown as md
from bleach.linkifier import Linker
from markupsafe import Markup

ALLOWED_TAGS = [
    "p", "br", "strong", "b", "em", "i", "u", "s", "del",
    "ul", "ol", "li", "blockquote", "code", "pre", "a", "hr", "h3", "h4",
]
ALLOWED_ATTRIBUTES = {"a": ["href", "title"]}
ALLOWED_PROTOCOLS = ["http", "https", "mailto"]


def _link_attrs(attrs, new=False):
    attrs[(None, "rel")] = "nofollow noopener noreferrer"
    return attrs


_linker = Linker(callbacks=[_link_attrs], skip_tags=["pre", "code"])


def render_markdown(text: str) -> str:
    """Markdown -> безопасный HTML (bleach). Единственный источник content_html."""
    if not text:
        return ""
    html = md.markdown(text, extensions=["extra", "sane_lists", "nl2br"])
    clean = bleach.clean(
        html,
        tags=ALLOWED_TAGS,
        attributes=ALLOWED_ATTRIBUTES,
        protocols=ALLOWED_PROTOCOLS,
        strip=True,
    )
    return str(_linker.linkify(clean))


def plain_text(text: str, limit: int = 220) -> str:
    """Краткий текст для превью: без markdown-разметки."""
    value = re.sub(r"[#*_`>\[\]()!]", "", text or "")
    value = re.sub(r"\s+", " ", value).strip()
    if len(value) <= limit:
        return value
    return value[: limit - 1].rsplit(" ", 1)[0] + "…"


def like_pattern(value: str) -> str:
    """Экранирует % и _ для LIKE ... ESCAPE '\\'."""
    escaped = (value or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def truncate(value: str, limit: int) -> str:
    """Обрезает текст по границе слова, чтобы не рвать слова посередине."""
    value = (value or "").strip()
    if len(value) <= limit:
        return value
    cut = value[: max(0, limit - 1)]
    space = cut.rfind(" ")
    if space > limit * 0.6:
        cut = cut[:space]
    return cut.rstrip(" ,.;:—-") + "…"


# ---------------------------------------------------------------------------
# Даты и числа
# ---------------------------------------------------------------------------
_MONTHS = [
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
]


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def timeago(value: str | None) -> str:
    dt = parse_dt(value)
    if not dt:
        return ""
    now = datetime.now(timezone.utc)
    seconds = (now - dt).total_seconds()
    if seconds < 60:
        return "только что"
    if seconds < 3600:
        minutes = int(seconds // 60)
        return f"{minutes} {plural(minutes, 'минуту', 'минуты', 'минут')} назад"
    if seconds < 86400:
        hours = int(seconds // 3600)
        return f"{hours} {plural(hours, 'час', 'часа', 'часов')} назад"
    days = int(seconds // 86400)
    if days == 1:
        return "вчера"
    if days < 7:
        return f"{days} {plural(days, 'день', 'дня', 'дней')} назад"
    return f"{dt.day} {_MONTHS[dt.month - 1]}"


def format_date(value: str | None, with_time: bool = False) -> str:
    dt = parse_dt(value)
    if not dt:
        return ""
    base = f"{dt.day} {_MONTHS[dt.month - 1]} {dt.year}"
    return f"{base}, {dt:%H:%M}" if with_time else base


def format_money(value: int | None) -> str:
    if value is None:
        return ""
    return f"{value:,}".replace(",", "\u00a0")


def salary_range(vacancy, high: int | None = None) -> str:
    if high is None and not isinstance(vacancy, int):
        low = vacancy["salary_from"] if vacancy["salary_from"] is not None else None
        high = vacancy["salary_to"] if vacancy["salary_to"] is not None else None
    else:
        low = vacancy
    if low and high:
        return f"{format_money(low)} – {format_money(high)} ₽"
    if low:
        return f"от {format_money(low)} ₽"
    if high:
        return f"до {format_money(high)} ₽"
    return ""


def initials(name: str) -> str:
    parts = [p for p in re.split(r"\s+", (name or "").strip()) if p]
    if not parts:
        return "?"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[1][0]).upper()


def display_name(user) -> str:
    if user is None:
        return "Пользователь"
    full = f"{user['first_name']} {user['last_name']}".strip()
    return full or user["nickname"]


# ---------------------------------------------------------------------------
# Валидация
# ---------------------------------------------------------------------------
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s.]+(\.[^@\s.]+)+$")
NICK_RE = re.compile(r"^[A-Za-zА-Яа-яЁё0-9_.-]{3,32}$")


def is_email(value: str) -> bool:
    return bool(EMAIL_RE.match((value or "").strip())) and len(value) <= 254


def validate_password(password: str) -> str | None:
    if not password or len(password) < 8:
        return "Пароль должен содержать не меньше 8 символов"
    if len(password) > 128:
        return "Пароль слишком длинный"
    if not re.search(r"[A-Za-zА-Яа-яЁё]", password) or not re.search(r"\d", password):
        return "Пароль должен содержать буквы и цифры"
    return None


def normalize_skills(raw: str, limit: int = 15) -> list[str]:
    items: list[str] = []
    seen: set[str] = set()
    for chunk in re.split(r"[,;\n]", raw or ""):
        name = chunk.strip()
        if not name:
            continue
        name = re.sub(r"\s+", " ", name)[:40]
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        items.append(name)
        if len(items) >= limit:
            break
    return items


def parse_int(value, default=None):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "",
    "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def slugify(value: str) -> str:
    lowered = (value or "").lower()
    transliterated = "".join(_TRANSLIT.get(ch, ch) for ch in lowered)
    slug = re.sub(r"[^a-z0-9]+", "-", transliterated).strip("-")
    return slug[:80] or "company"


def unique_slug(base: str, exists) -> str:
    slug = slugify(base)
    candidate = slug
    suffix = 2
    while exists(candidate):
        candidate = f"{slug}-{suffix}"
        suffix += 1
    return candidate


# ---------------------------------------------------------------------------
# Пагинация
# ---------------------------------------------------------------------------
@dataclass
class Pagination:
    page: int
    per_page: int
    total: int

    @property
    def pages(self) -> int:
        return max(1, math.ceil(self.total / self.per_page)) if self.total else 1

    @property
    def limit(self) -> int:
        return self.per_page

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.per_page

    @property
    def has_prev(self) -> bool:
        return self.page > 1

    @property
    def has_next(self) -> bool:
        return self.page < self.pages

    def window(self, radius: int = 2) -> list[int | None]:
        pages = {1, self.pages}
        pages.update(range(max(1, self.page - radius), min(self.pages, self.page + radius) + 1))
        result: list[int | None] = []
        prev = 0
        for page in sorted(pages):
            if prev and page - prev > 1:
                result.append(None)
            result.append(page)
            prev = page
        return result


def paginate(total: int, page, per_page: int) -> Pagination:
    page_num = max(1, parse_int(page, 1) or 1)
    per_page = max(1, per_page)
    pages = max(1, math.ceil(total / per_page)) if total else 1
    return Pagination(page=min(page_num, pages), per_page=per_page, total=total)


def markdown_filter(text: str) -> Markup:
    return Markup(render_markdown(text))


def urlencode_params(**kwargs) -> str:
    from urllib.parse import urlencode

    return urlencode({k: v for k, v in kwargs.items() if v not in (None, "", [])})
