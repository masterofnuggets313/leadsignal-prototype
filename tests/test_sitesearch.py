"""Проверки поиска сайта компании по названию и ИНН.

Смысл. Чужой сайт в карточке — это чужие контакты и звонок не тому человеку.
Поэтому агрегаторы отбрасываются, а кандидат берётся только если сходство
с компанией не ниже порога 0.51.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from leadgen import sitesearch  # noqa: E402

checks = 0


def ok(label: str) -> None:
    global checks
    checks += 1
    print(f"  ok  {label}")


def eq(got, want, label: str) -> None:
    if got != want:
        raise AssertionError(f"{label}: получено {got!r}, ожидалось {want!r}")
    ok(label)


def truthy(value, label: str) -> None:
    if not value:
        raise AssertionError(f"{label}: получено {value!r}")
    ok(label)


def main() -> int:
    # 1. ИНН на странице — сильный признак, порог пройден.
    score, reasons = sitesearch.similarity(
        "ЗАРУБЕЖТРАНССТРОЙ", "7708000427",
        "ОАО Зарубежтрансстрой, ИНН 7708000427, Москва", "https://example.ru",
    )
    truthy(score >= 0.51, "ИНН на странице проходит порог")
    truthy("ИНН на странице" in reasons, "причина ИНН названа")

    # 2. Полное совпадение названия — тоже проходит.
    score, _ = sitesearch.similarity(
        "СТРОЙ-ДОС", "", "ООО Строй-Дос — контакты, телефон, схема проезда",
        "https://stroydos.ru",
    )
    truthy(score >= 0.51, "полное совпадение названия проходит порог")

    # 3. Случайный сайт не проходит.
    score, _ = sitesearch.similarity(
        "СТРОЙ-ДОС", "7724220081",
        "Новости спорта, футбол, хоккей, трансляции матчей", "https://sports.ru",
    )
    truthy(score < 0.51, "посторонний сайт порог не проходит")

    # 4. Агрегаторы отбрасываются.
    truthy(sitesearch.is_aggregator("https://www.rusprofile.ru/id/1015538"), "rusprofile — агрегатор")
    truthy(sitesearch.is_aggregator("https://checko.ru/company/stroy-dos"), "checko — агрегатор")
    truthy(not sitesearch.is_aggregator("https://stroydos.ru/kontakty"), "сайт компании — не агрегатор")

    # 5. find_site выбирает настоящий сайт среди агрегаторов.
    def fake_searcher(query, limit=5):
        return [
            {"url": "https://www.rusprofile.ru/id/1015538", "title": "РусПрофиль"},
            {"url": "https://stroydos.ru", "title": "СТРОЙ-ДОС"},
        ]

    def fake_fetcher(url):
        if "stroydos" in url:
            return "ООО СТРОЙ-ДОС — строительство, контакты, телефон"
        return "каталог компаний"

    found = sitesearch.find_site("СТРОЙ-ДОС", "7724220081", searcher=fake_searcher, fetcher=fake_fetcher)
    truthy(found is not None, "сайт найден среди агрегаторов")
    eq(found["site"], "https://stroydos.ru", "выбран настоящий сайт")
    truthy(found["score"] >= 0.51, "сходство выше порога")

    # 6. Если нашлись только агрегаторы — сайта нет.
    def only_agg(query, limit=5):
        return [{"url": "https://checko.ru/company/xxx", "title": "Checko"}]

    eq(sitesearch.find_site("СТРОЙ-ДОС", "7724220081", searcher=only_agg, fetcher=fake_fetcher), None,
       "только агрегаторы — сайт не найден")

    # 7. Если сходство ниже порога — сайт не берём.
    found = sitesearch.find_site("АЛЬФА-СТРОЙ", "7700000000", searcher=fake_searcher, fetcher=fake_fetcher)
    eq(found, None, "слабое сходство — сайт не берём")

    print(f"\nвсе проверки пройдены ({checks})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
