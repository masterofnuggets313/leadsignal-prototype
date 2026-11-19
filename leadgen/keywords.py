"""Словари ролей. Отдельным модулем, чтобы источники и резолвер не тянули друг друга."""
from __future__ import annotations

import re

from .models import RoleClass

# Порядок важен: сначала проверяются решающие роли.
DECISION_MAKER_KEYWORDS = [
    "генеральный директор",
    "исполнительный директор",
    "коммерческий директор",
    "технический директор",
    "финансовый директор",
    "операционный директор",
    "директор по",
    "директор",
    "основатель",
    "соучредитель",
    "со-основатель",
    "президент",
    "вице-президент",
    "управляющий",
    "глава",
    "руководитель",
    "партнёр",
    "партнер",
    "владелец",
    "founder",
    "co-founder",
    "owner",
    "ceo",
    "cto",
    "coo",
    "cfo",
    "cio",
    "cmo",
    "cpo",
    "vp",
    "head of",
]

INFLUENCER_KEYWORDS = [
    "менеджер",
    "тимлид",
    "team lead",
    "teamlead",
    "начальник отдела",
    "product manager",
    "продакт",
    "продукт-менеджер",
    "архитектор",
    "аналитик",
    "инженер",
    "разработчик",
    "lead",
    "специалист",
]


def _pattern(keyword: str) -> re.Pattern[str]:
    escaped = re.escape(keyword)
    return re.compile(rf"(?<![а-яёa-z]){escaped}(?![а-яёa-z])", re.IGNORECASE)


_DM_PATTERNS = [(kw, _pattern(kw)) for kw in DECISION_MAKER_KEYWORDS]
_INF_PATTERNS = [(kw, _pattern(kw)) for kw in INFLUENCER_KEYWORDS]


def has_role(text: str) -> str | None:
    """Возвращает найденную роль в нормальном виде или None."""
    if not text:
        return None
    for kw, pat in _DM_PATTERNS:
        if pat.search(text):
            return kw
    for kw, pat in _INF_PATTERNS:
        if pat.search(text):
            return kw
    return None


def classify_role(role: str) -> RoleClass:
    if not role:
        return "unknown"
    low = role.lower()
    for kw, pat in _DM_PATTERNS:
        if pat.search(low):
            return "decision_maker"
    for kw, pat in _INF_PATTERNS:
        if pat.search(low):
            return "influencer"
    return "unknown"
