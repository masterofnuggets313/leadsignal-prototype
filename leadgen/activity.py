"""Маркер активности компании по вакансиям hh.

hh — не источник поиска компаний, а индикатор: нанимает компания или нет,
какие роли ищет. Сводка кладётся в `companies.activity` и показывается в
карточке как «что происходит в компании».

Сводку пишет либо шаблон, либо LLM (если в конфиге включён llm и задан
base_url + model) — тогда текст получается человечнее: «перестраивает отдел
продаж, ищет 3 менеджеров и руководителя направления».
"""
from __future__ import annotations

import logging
import os
import re

from . import hh

log = logging.getLogger(__name__)

LEGAL_FORMS = {"ооо", "оао", "зао", "пао", "ао", "ип", "нко", "гуп", "муп", "фгуп", "нао"}


def _tokens(text: str) -> set[str]:
    words = re.findall(r"[a-zа-я0-9]+", (text or "").lower())
    return {w for w in words if w not in LEGAL_FORMS and len(w) >= 3}


def match_score(name: str, candidate: str) -> float:
    """Доля слов названия, найденных в названии работодателя."""
    left, right = _tokens(name), _tokens(candidate)
    if not left or not right:
        return 0.0
    return len(left & right) / len(left)


def hh_activity(name: str, area: int = hh.AREA_MOSCOW, pages: int = 1) -> dict | None:
    """Найти компанию на hh по названию и вернуть её вакансии.

    Возвращает {company, vacancies, roles, score} или None, если совпадения нет.
    """
    name = (name or "").strip()
    if not name:
        return None
    try:
        signals = hh.hiring_signals(name, area=area, pages=pages)
    except Exception as exc:  # noqa: BLE001 — hh может не ответить
        log.warning("hh-маркер «%s»: %s", name[:40], exc)
        return None
    best, best_score = None, 0.0
    for signal in signals or []:
        score = match_score(name, signal.company)
        if score > best_score:
            best, best_score = signal, score
    if best is None or best_score < 0.5:
        return None
    return {
        "company": best.company,
        "vacancies": best.vacancies,
        "roles": list(best.roles[:4]),
        "score": round(best_score, 2),
    }


def _llm_summary(activity: dict, cfg: dict | None) -> str:
    """Короткая сводка от LLM, если она включена в конфиге."""
    llm = (cfg or {}).get("llm") or {}
    if not llm.get("enabled") or not llm.get("base_url") or not llm.get("model"):
        return ""
    key = os.environ.get("LLM_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""
    try:
        import requests

        payload = {
            "model": llm["model"],
            "messages": [
                {"role": "system", "content": "Ты аналитик продаж. По данным о вакансиях компании напиши 1–2 предложения: что происходит в компании и что это значит для продавца. Без воды."},
                {"role": "user", "content": f"Компания: {activity.get('company')}. Вакансий: {activity.get('vacancies')}. Роли: {', '.join(activity.get('roles') or [])}"},
            ],
            "temperature": 0.3,
        }
        response = requests.post(
            llm["base_url"].rstrip("/") + "/chat/completions",
            json=payload,
            headers={"Authorization": f"Bearer {key}"} if key else {},
            timeout=30,
        )
        response.raise_for_status()
        return str(response.json()["choices"][0]["message"]["content"]).strip()[:400]
    except Exception as exc:  # noqa: BLE001 — LLM не должен ронять прогон
        log.warning("LLM-сводка не сработала: %s", exc)
        return ""


def summary(activity: dict | None, cfg: dict | None = None) -> str:
    """Текст «что происходит в компании»."""
    if not activity:
        return "На hh вакансий не найдено — явной активности не видно."
    text = _llm_summary(activity, cfg)
    if text:
        return text
    roles = [r for r in (activity.get("roles") or []) if r][:3]
    parts = [f"Нанимает: {activity['vacancies']} вакансий"]
    if roles:
        parts.append("ищет: " + ", ".join(roles))
    return "; ".join(parts) + "."
