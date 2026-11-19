#!/usr/bin/env python3
"""Офлайн-тесты арбитра: проверяем, что он отклоняет выдумки модели. Без сети.

    python -m tests.test_arbiter

Арбитр бесполезен, если принимает любой ответ. Здесь проверяется, что
версия с посторонней ссылкой, несуществующим человеком или каналом-гипотезой
при вердикте «yes» не проходит.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from leadgen.arbiter import (  # noqa: E402
    build_bundle,
    evidence_urls,
    parse_verdicts,
    validate_verdict,
)

SITE = "https://pereezd.ru/team"
EGRUL = "https://dadata.ru/7700000000"

LEAD = {
    "id": 7,
    "name": "Переезд",
    "domain": "pereezd.ru",
    "inn": "7700000000",
    "legal_name": "ООО «Переезд»",
    "legal_status": "ACTIVE",
    "director_name": "Усачев Аркадий Анатольевич",
    "director_post": "Генеральный директор",
    "industry": "Логистика",
    "size": "до 50",
    "total_open": 12,
    "trigger_vacancies": 4,
    "trigger_share": 0.33,
    "strength": "hot",
    "roles": "Руководитель отдела продаж",
    "people": [
        {
            "id": 1,
            "full_name": "Усачев Аркадий Анатольевич",
            "role": "Генеральный директор",
            "role_class": "decision_maker",
            "score": 0.72,
            "verdict": "yes",
            "sources_agree": 2,
            "reasons": "роль решающая; два источника",
            "channels": [
                {"kind": "email", "value": "info@pereezd.ru", "is_valid": True,
                 "guessed": False, "strength": 1, "check_note": "MX есть",
                 "source_url": SITE},
                {"kind": "email", "value": "a.usagev@pereezd.ru", "is_valid": True,
                 "guessed": True, "strength": 1, "check_note": "паттерн",
                 "source_url": SITE},
            ],
            "evidence": [
                {"source_kind": "website", "url": SITE, "quote": "Аркадий Усачев, директор"},
                {"source_kind": "egrul", "url": EGRUL, "quote": "Усачев Аркадий Анатольевич"},
            ],
        }
    ],
    "company_channels": [
        {"kind": "telegram", "value": "pereezd_tg", "is_valid": True,
         "note": "опубликован на сайте", "source_url": SITE},
    ],
}

GOOD = {
    "company_id": 7,
    "chosen_person": "Усачев Аркадий Анатольевич",
    "role_fit": "decision_maker",
    "verdict": "yes",
    "confidence": 0.78,
    "reasoning": "Директор подтверждён двумя независимыми источниками: сайтом и ЕГРЮЛ.",
    "citations": [SITE, EGRUL],
    "best_channel": "info@pereezd.ru",
    "next_step": "Написать на общий адрес и попросить соединить с Аркадием.",
}

BAD = [
    (
        "выдуманная ссылка",
        {**GOOD, "citations": ["https://example.com/made-up"]},
    ),
    (
        "человек не из списка",
        {**GOOD, "chosen_person": "Иван Петров"},
    ),
    (
        "канал не из бандла",
        {**GOOD, "best_channel": "@somebodyelse"},
    ),
    (
        "yes с каналом-гипотезой",
        {**GOOD, "best_channel": "a.usagev@pereezd.ru"},
    ),
    (
        "вердикт без ссылок",
        {**GOOD, "citations": []},
    ),
    (
        "пустое обоснование",
        {**GOOD, "reasoning": "ок"},
    ),
    (
        "confidence вне диапазона",
        {**GOOD, "confidence": 1.7},
    ),
    (
        "неизвестный вердикт",
        {**GOOD, "verdict": "maybe"},
    ),
    (
        "чужой company_id",
        {**GOOD, "company_id": 99},
    ),
]


def main() -> int:
    checks: list[tuple[str, bool]] = []
    bundle = build_bundle(LEAD)

    print("[бандл]")
    checks.append(("компания попала в бандл", bundle["company"]["name"] == "Переезд"))
    checks.append(("кандидат попал", len(bundle["candidates"]) == 1))
    checks.append(("канал компании попал", len(bundle["company_channels"]) == 1))
    checks.append(("оба доказательства в наборе", evidence_urls(bundle) == {SITE, EGRUL}))
    checks.append(("цитата обрезана", all(len(e["quote"]) <= 220 for e in bundle["candidates"][0]["evidence"])))

    print("\n[годный вердикт]")
    ok, error = validate_verdict(GOOD, bundle)
    checks.append(("принят без ошибок", ok))
    if not ok:
        print(f"    причина отказа: {error}")

    print("\n[выдумки отклоняются]")
    for name, verdict in BAD:
        ok, _error = validate_verdict(verdict, bundle)
        checks.append((name, not ok))

    print("\n[разбор ответа модели]")
    checks.append(("JSON-массив", len(parse_verdicts('[{"company_id":1},{"company_id":2}]')) == 2))
    checks.append(("JSONL с запятыми", len(parse_verdicts('{"company_id":1},\n{"company_id":2}')) == 2))
    checks.append(("мусор пропущен", parse_verdicts("не json") == []))
    checks.append(("пустой ответ", parse_verdicts("") == []))

    failed = [name for name, ok in checks if not ok]
    for name, ok in checks:
        print(f"  {'ok' if ok else 'ФЕЙЛ'}  {name}")

    print()
    if failed:
        print(f"провалено {len(failed)} из {len(checks)}")
        return 1
    print(f"все проверки пройдены ({len(checks)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
