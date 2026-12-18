"""ИИ-анализ публикаций о компании — независимый модуль.

Если LLM не подключён (`llm.enabled: false` или не заданы base_url/model),
`analyze()` возвращает None: публикация сохраняется без автоматической
классификации. ИИ не создаёт факты, которых нет в публикации, — только
разбирает уже найденный текст.
"""
from __future__ import annotations

import json
import logging
import os

log = logging.getLogger(__name__)

EVENT_TYPES = (
    "открытие", "расширение", "сделка", "контракт", "назначение",
    "переезд", "запуск", "суд", "санкции", "финансы", "прочее",
)


def enabled(cfg: dict | None) -> bool:
    llm = (cfg or {}).get("llm") or {}
    return bool(llm.get("enabled") and llm.get("base_url") and llm.get("model"))


def analyze(publication: dict, company_name: str, cfg: dict | None = None) -> dict | None:
    """Вернуть {relevant, event_type, event_date, summary} или None (LLM выключен).

    `publication` — {title, url, description}; `company_name` — название компании.
    """
    if not enabled(cfg):
        return None
    llm = (cfg or {}).get("llm") or {}
    key = os.environ.get("LLM_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""
    try:
        import requests

        payload = {
            "model": llm["model"],
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Ты аналитик. По заголовку и сниппету публикации определи, относится ли она "
                        "к указанной компании и какое событие описано. Не придумывай факты, которых "
                        "нет в тексте. Ответ — строго JSON: "
                        '{"relevant": true|false, "event_type": "открытие|расширение|сделка|контракт|'
                        'назначение|переезд|запуск|суд|санкции|финансы|прочее", '
                        '"event_date": "YYYY-MM-DD или пусто", "summary": "1 предложение"}'
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"Компания: {company_name}\n"
                        f"Заголовок: {publication.get('title', '')}\n"
                        f"Сниппет: {publication.get('description', '')}\n"
                        f"URL: {publication.get('url', '')}"
                    ),
                },
            ],
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
        }
        response = requests.post(
            llm["base_url"].rstrip("/") + "/chat/completions",
            json=payload,
            headers={"Authorization": f"Bearer {key}"} if key else {},
            timeout=30,
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
        data = json.loads(content)
        if not isinstance(data, dict):
            return None
        event_type = str(data.get("event_type") or "").strip().lower()
        if event_type not in EVENT_TYPES:
            event_type = "прочее" if event_type else ""
        return {
            "relevant": bool(data.get("relevant", True)),
            "event_type": event_type,
            "event_date": str(data.get("event_date") or "")[:10],
            "summary": str(data.get("summary") or "")[:300],
        }
    except Exception as exc:  # noqa: BLE001 — ИИ не должен ронять прогон
        log.warning("ИИ-анализ публикации не сработал: %s", str(exc)[:160])
        return None
