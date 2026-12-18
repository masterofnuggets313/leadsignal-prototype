"""Проверки новостей как повода: дата, отсев агрегаторов, совпадение названия."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from leadgen import news  # noqa: E402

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
    # 1. Дата из текста.
    eq(news.parse_date("Компания открыла филиал 12 декабря 2026 года"), "2026-12-12", "дата словами")
    eq(news.parse_date("отчёт от 05.12.2026"), "2026-12-05", "дата цифрами")
    eq(news.parse_date("публикация 2026-12-10"), "2026-12-10", "ISO-дата")
    eq(news.parse_date("без даты"), "", "даты нет")

    # 2. Агрегаторы — не новости.
    truthy(not news.is_news_source("https://www.rusprofile.ru/id/1015538"), "rusprofile — не новость")
    truthy(not news.is_news_source("https://checko.ru/company/x"), "checko — не новость")
    truthy(news.is_news_source("https://www.kommersant.ru/doc/123"), "Коммерсант — новость")

    # 3. find_news: агрегатор отброшен, новость с названием взята.
    def searcher(query, limit=5):
        return [
            {"url": "https://www.rusprofile.ru/id/1", "title": "СТРОЙ-ДОС — реквизиты", "description": "ИНН"},
            {"url": "https://www.kommersant.ru/doc/123", "title": "СТРОЙ-ДОС открыла новый филиал", "description": "12 декабря 2026"},
        ]

    found = news.find_news("СТРОЙ-ДОС", "", searcher=searcher)
    truthy(found is not None, "новость найдена")
    eq(found["url"], "https://www.kommersant.ru/doc/123", "выбрана новость, а не агрегатор")
    eq(found["date"], "2026-12-12", "дата новости разобрана")

    # 4. Новость про другую компанию не подходит.
    def other(query, limit=5):
        return [{"url": "https://www.kommersant.ru/doc/9", "title": "Другая компания открыла офис", "description": "новости"}]

    eq(news.find_news("СТРОЙ-ДОС", "", searcher=other), None, "чужая новость не подходит")

    # 5. Пустая выдача — None.
    eq(news.find_news("СТРОЙ-ДОС", "", searcher=lambda q, limit=5: []), None, "пустая выдача — None")

    # Карточка каталога и страница «о компании» — не новость (проверка после 18.12).
    truthy(not news.is_news_url("https://sfera.fm/companies/materialy-i-komplektuyushchie/oborudovanie/kompo"),
           "каталог companies/ не новость")
    truthy(not news.is_news_url("https://kompo.by/about"), "страница about не новость")
    truthy(not news.is_news_url("https://www.novostroy-m.ru/kompanii/coldy/news"),
           "ленда новостей не публикация")
    truthy(not news.is_newsy("ООО Машиностроительное предприятие КОМПО", "https://sfera.fm/companies/x/kompo"),
           "заголовок каталога не похож на событие")
    truthy(news.is_newsy("«КОМПО» объявил о партнерстве", "https://www.rbc.ru/business/123"),
           "заголовок о партнерстве новость")

    print(f"\nвсе проверки пройдены ({checks})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
