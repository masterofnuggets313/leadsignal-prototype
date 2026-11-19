#!/usr/bin/env python3
"""Офлайн-тесты веб-поиска: разбор выдачи и формулировка запросов. Без сети.

    python -m tests.test_websearch

Фикстура `tests/fixtures/ddg_results.html` — настоящая выдача DuckDuckGo Lite
на запрос `"Ушаков Александр" НОРДТЕКС`, сохранённая целиком. Проверяем, что
парсер достаёт из неё ссылки, заголовки и описания, а не пустоту.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from leadgen import websearch  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "ddg_results.html"


def main() -> int:
    checks: list[tuple[str, bool]] = []
    html = FIXTURE.read_text(encoding="utf-8", errors="ignore")

    print("[разбор реальной выдачи]")
    results = websearch.parse(html)
    checks.append(("три результата", len(results) == 3))
    checks.append((
        "ссылка на Контур.Фокус",
        any("focus.kontur.ru" in r["url"] for r in results),
    ))
    checks.append((
        "заголовок прочитан",
        any("НОРДТЕКС" in r["title"] for r in results),
    ))
    checks.append((
        "описание прочитано",
        any("генеральный директор" in r["snippet"].lower() for r in results),
    ))
    checks.append(("сущности HTML раскрыты", not any("&quot;" in r["title"] for r in results)))
    checks.append(("описания не пустые", all(r["snippet"] for r in results)))

    print("\n[пустой и битый ввод]")
    checks.append(("пустая строка", websearch.parse("") == []))
    checks.append(("мусор без ссылок", websearch.parse("<html><body>нет</body></html>") == []))

    print("\n[запросы: от точного к широкому]")
    queries = websearch.person_queries("Шуляк Сергей Александрович", "DSM Group", "dsm.ru")
    checks.append(("ФИО в кавычках", queries[0] == '"Шуляк Сергей Александрович" "DSM Group"'))
    checks.append(("есть запрос по домену", any("dsm.ru" in q for q in queries)))
    checks.append(("есть site:vk.com", any("site:vk.com" in q for q in queries)))
    checks.append(("есть site:t.me", any("site:t.me" in q for q in queries)))
    checks.append(("без ФИО — пусто", websearch.person_queries("", "X", "x.ru") == []))
    checks.append((
        "без компании и домена остаются сети",
        len(websearch.person_queries("Иван Петров", "", "")) == 2,
    ))

    print("\n[капча распознаётся]")
    captcha = "Unfortunately, bots use DuckDuckGo too. Please complete the following challenge"
    checks.append(("признак капчи в тексте", websearch._CAPTCHA in captcha.lower()))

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
