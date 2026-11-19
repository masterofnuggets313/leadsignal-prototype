"""LLM-арбитр: сверка найденного и решение, кому писать.

Зачем нужен. Правила и score считают формально: два источника сошлись —
0.72. Но они не видят смысла. Пример из прогона: на сайте `nord-tex.ru`
в блоке команды стоит «Нина Щетинина, директор по развитию», в ЕГРЮЛ
генеральный — «Ушаков Александр Александрович». Формально это два
источника про одну компанию; по смыслу — два разных человека и разные роли.

Как устроено. Арбитр НЕ ходит в сеть и НЕ ищет людей. Он получает готовый
бандл (компания + кандидаты + каналы + доказательства) и возвращает
вердикт. Модель подключается снаружи: сейчас это облачная модель вручную,
потом — API на VPS. Точка подключения одна: `render_prompt` и
`parse_verdicts`.

Главное правило — доказательность. Каждое утверждение обязано ссылаться
на URL, который уже есть в бандле. Ссылка на посторонний источник или
выдуманный адрес — вердикт отклоняется целиком, а не «поправляется».
Иначе арбитр превращается в генератор уверенных выдумок.
"""
from __future__ import annotations

import json
from typing import Any

VERDICTS = ("yes", "unknown", "no")
ROLE_FITS = ("decision_maker", "influencer", "unknown")

SYSTEM_RULES = """Ты — арбитр в системе лидогенерации. На входе одна компания, \
кандидаты в ЛПР и все контакты, которые удалось найти.

Твоя задача — решить, есть ли здесь конкретный человек, которому имеет смысл \
писать, и по какому каналу. Ты не ищешь новых людей и не придумываешь контакты.

Жёсткие правила:
1. Опирайся ТОЛЬКО на блок evidence. Каждое утверждение подкрепляй URL, \
который в этом блоке есть. Посторонние ссылки запрещены.
2. Один источник — вердикт не выше "unknown". Два независимых — можно "yes".
3. Если ФИО на сайте и руководитель в ЕГРЮЛ расходятся, это разные люди. \
Не склеивай их и не выбирай «похожего».
4. Канал с guessed=true — это гипотеза по шаблону адреса, а не найденный \
контакт. Так и называй.
5. Если канала нет — скажи прямо. Пустой канал лучше выдуманного.
6. Не добавляй людей, которых нет в списке кандидатов.
7. Компания-агентство или компания с сотнями вакансий — плохой лид для \
холодного письма. Это законный повод для "no".
"""

RESPONSE_SHAPE = """Ответь строго одним JSON-объектом без markdown и пояснений:

{
  "company_id": <int, как в бандле>,
  "chosen_person": "<ФИО из списка кандидатов или null>",
  "role_fit": "decision_maker" | "influencer" | "unknown",
  "verdict": "yes" | "unknown" | "no",
  "confidence": <0.0-1.0>,
  "reasoning": "<2-4 предложения по-русски: почему именно так>",
  "citations": ["<URL из evidence>", ...],
  "best_channel": "<@username, email или null>",
  "next_step": "<что сделать дальше, одним предложением>"
}
"""


def _person_bundle(person: dict) -> dict:
    return {
        "id": person.get("id"),
        "full_name": person.get("full_name", ""),
        "role": person.get("role", ""),
        "role_class": person.get("role_class", "unknown"),
        "score": person.get("score"),
        "rule_verdict": person.get("verdict"),
        "sources_agree": person.get("sources_agree"),
        "rule_reasons": [
            r for r in (person.get("reasons") or "").split("; ") if r
        ],
        "channels": [
            {
                "kind": c.get("kind"),
                "value": c.get("value"),
                "valid": bool(c.get("is_valid")),
                "guessed": bool(c.get("guessed")),
                "strength": c.get("strength"),
                "note": c.get("check_note", ""),
                "source_url": c.get("source_url", ""),
            }
            for c in person.get("channels", [])
        ],
        "evidence": [
            {
                "source_kind": e.get("source_kind", ""),
                "url": e.get("url", ""),
                "quote": (e.get("quote") or "")[:220],
            }
            for e in person.get("evidence", [])
        ],
    }


def build_bundle(lead: dict) -> dict:
    """Собрать бандл для одной компании из строки `get_lead`."""
    people = [_person_bundle(p) for p in lead.get("people", [])]
    company_channels = [
        {
            "kind": c.get("kind"),
            "value": c.get("value"),
            "valid": bool(c.get("is_valid")),
            "note": c.get("check_note", ""),
            "source_url": c.get("source_url", ""),
        }
        for c in lead.get("company_channels", [])
    ]
    return {
        "company_id": lead.get("id"),
        "company": {
            "name": lead.get("name", ""),
            "domain": lead.get("domain", ""),
            "inn": lead.get("inn", ""),
            "legal_name": lead.get("legal_name", ""),
            "legal_status": lead.get("legal_status", ""),
            "director_name": lead.get("director_name", ""),
            "director_post": lead.get("director_post", ""),
            "industry": lead.get("industry", ""),
            "size": lead.get("size", ""),
            "total_open": lead.get("total_open"),
            "trigger_vacancies": lead.get("trigger_vacancies"),
            "trigger_share": lead.get("trigger_share"),
            "strength": lead.get("strength", ""),
            "roles": lead.get("roles", ""),
        },
        "candidates": people,
        "company_channels": company_channels,
    }


def evidence_urls(bundle: dict) -> set[str]:
    """Все URL, на которые арбитру разрешено ссылаться.

    Только настоящие адреса: `pattern:company.ru` — это служебная пометка
    «адрес собран по шаблону», а не доказательство. Ссылаться на неё нельзя.
    """
    urls: set[str] = set()

    def add(value: str) -> None:
        if value and value.startswith(("http://", "https://")):
            urls.add(value)

    for person in bundle.get("candidates", []):
        for item in person.get("evidence", []):
            add(item.get("url", ""))
        for channel in person.get("channels", []):
            add(channel.get("source_url", ""))
    for channel in bundle.get("company_channels", []):
        add(channel.get("source_url", ""))
    return urls


def render_prompt(bundle: dict) -> str:
    """Промпт для модели. Бандл — единственный источник фактов."""
    return (
        SYSTEM_RULES
        + "\nДанные:\n```json\n"
        + json.dumps(bundle, ensure_ascii=False, indent=2)
        + "\n```\n\n"
        + RESPONSE_SHAPE
    )


def validate_verdict(verdict: Any, bundle: dict) -> tuple[bool, str]:
    """Проверить ответ модели. Возвращает (годен, причина отказа)."""
    if not isinstance(verdict, dict):
        return False, "ответ не объект"

    if verdict.get("company_id") != bundle.get("company_id"):
        return False, "company_id не совпадает с бандлом"

    if verdict.get("verdict") not in VERDICTS:
        return False, f"verdict вне {VERDICTS}"

    if verdict.get("role_fit") not in ROLE_FITS:
        return False, f"role_fit вне {ROLE_FITS}"

    confidence = verdict.get("confidence")
    if not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
        return False, "confidence не число 0..1"

    reasoning = verdict.get("reasoning")
    if not isinstance(reasoning, str) or len(reasoning.strip()) < 20:
        return False, "reasoning пустой или слишком короткий"

    # Человек — только из списка кандидатов.
    names = {p.get("full_name") for p in bundle.get("candidates", [])}
    chosen = verdict.get("chosen_person")
    if chosen not in names and chosen is not None:
        return False, f"человек {chosen!r} не из списка кандидатов"

    # Канал — только из найденных.
    known_channels = {
        c.get("value")
        for p in bundle.get("candidates", [])
        for c in p.get("channels", [])
    } | {c.get("value") for c in bundle.get("company_channels", [])}
    best = verdict.get("best_channel")
    if best is not None and best not in known_channels:
        return False, f"канал {best!r} не найден в бандле"

    # Доказательность: каждая ссылка обязана быть в бандле.
    citations = verdict.get("citations")
    if not isinstance(citations, list):
        return False, "citations не список"
    allowed = evidence_urls(bundle)
    unknown = [c for c in citations if c not in allowed]
    if unknown:
        return False, f"ссылки вне бандла: {unknown[:3]}"

    if verdict.get("verdict") != "no" and not citations:
        return False, "вердикт без единой ссылки-доказательства"

    # Канал не может быть гипотезой при вердикте yes.
    if verdict.get("verdict") == "yes" and best:
        guessed = {
            c.get("value")
            for p in bundle.get("candidates", [])
            for c in p.get("channels", [])
            if c.get("guessed")
        }
        if best in guessed:
            return False, "yes с каналом-гипотезой: это не подтверждённый контакт"

    return True, ""


def parse_verdicts(payload: str | list) -> list[dict]:
    """Разобрать ответ модели: JSON-массив или JSONL."""
    if isinstance(payload, list):
        return payload
    text = (payload or "").strip()
    if not text:
        return []
    if text.startswith("["):
        data = json.loads(text)
        return [item for item in data if isinstance(item, dict)]
    out = []
    for line in text.splitlines():
        line = line.strip().rstrip(",")
        if not line or line in "[]":
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            out.append(item)
    return out
