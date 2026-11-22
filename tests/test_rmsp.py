"""Проверки реестра МСП: разбор записей, пагинация, фильтр территории.

Смысл. Реестр это единственный проверенный источник широкого пула: ИНН, ОГРН,
регион, ОКВЭД и признак госконтрактов. Если разбор записи сдвинется на поле,
в базу пойдет чужой ИНН, и карточка будет выглядеть достоверной. Поэтому
записи в фикстуре повторяют настоящий ответ портала.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from leadgen import rmsp  # noqa: E402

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
        raise AssertionError(f"{label}: пусто")
    ok(label)


def falsy(value, label: str) -> None:
    if value:
        raise AssertionError(f"{label}: ожидалось пусто, получено {value!r}")
    ok(label)


# Записи сняты с ответа rmsp.nalog.ru/search-proc.json 22.11.2026.
ROWS = [
    {
        "ogrn": "1250100002459", "inn": "0100013420", "regioncode": "01",
        "okved1": "46.44.2", "okved1name": "Торговля оптовая чистящими средствами",
        "citytype": "г.", "cityname": "Майкоп",
        "name_ex": 'ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "ВСЕ ДЛЯ КЛИНИНГА"',
        "nptype": "UL", "has_contracts": 0, "is_active": 0,
    },
    {
        "ogrn": "1157746123456", "inn": "7701234567", "regioncode": "77",
        "okved1": "81.21", "okved1name": "Деятельность по общей уборке зданий",
        "citytype": "г.", "cityname": "Москва",
        "name_ex": 'ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "ЧИСТЫЙ ДОМ"',
        "nptype": "UL", "has_contracts": 1, "is_active": 1,
    },
    {
        "ogrn": "316665800123456", "inn": "665812345678", "regioncode": "66",
        "okved1": "81.21.1", "okved1name": "Уборка производственных помещений",
        "citytype": "г.", "cityname": "Екатеринбург",
        "name_ex": "ИНДИВИДУАЛЬНЫЙ ПРЕДПРИНИМАТЕЛЬ ИВАНОВ ИВАН ИВАНОВИЧ",
        "nptype": "IP", "has_contracts": 0, "is_active": 1,
    },
    {"ogrn": "", "inn": "", "name_ex": "", "cityname": ""},
]


def main() -> int:
    # 1. Название чистится от организационно-правовой формы.
    eq(rmsp.clean_name('ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "ВСЕ ДЛЯ КЛИНИНГА"'),
       "Все для клининга", "форма ООО убрана, кавычки сняты")
    eq(rmsp.clean_name("ПУБЛИЧНОЕ АКЦИОНЕРНОЕ ОБЩЕСТВО РОМАШКА"),
       "Ромашка", "форма ПАО убрана")
    eq(rmsp.clean_name("ИНДИВИДУАЛЬНЫЙ ПРЕДПРИНИМАТЕЛЬ ИВАНОВ ИВАН ИВАНОВИЧ"),
       "Иванов иван иванович", "форма ИП убрана")
    eq(rmsp.clean_name(""), "", "пустое название остается пустым")
    eq(rmsp.clean_name("ООО Ромашка"), "ООО Ромашка",
       "короткая форма не убирается: правил на все сокращения нет")

    # 2. Разбор записей: поля на своих местах, пустая запись отброшена.
    companies = rmsp.parse_rows(ROWS)
    eq(len(companies), 3, "пустая запись отброшена")
    first = companies[0]
    eq(first.name, "Все для клининга", "название разобрано")
    eq(first.inn, "0100013420", "ИНН разобран")
    eq(first.region_code, "01", "код региона разобран")
    eq(first.okved, "46.44.2", "ОКВЭД разобран")
    eq(first.city, "Майкоп", "город разобран")
    eq(first.kind, "UL", "тип организации разобран")
    eq(first.has_contracts, False, "признак госконтрактов прочитан как ложь")
    eq(companies[1].has_contracts, True, "признак госконтрактов прочитан как истина")
    eq(companies[2].inn, "665812345678", "ИНН предпринимателя разобран")

    # 3. Пагинация: две страницы, второй запрос не нужен при достижении потолка.
    calls = []

    def fetch_two_pages(query, page):
        calls.append(page)
        if page == 1:
            return {"rowCount": 2423, "data": ROWS[:2]}
        return {"rowCount": 2423, "data": ROWS[2:]}

    result = rmsp.search("клининг", pages=2, limit=10, fetch=fetch_two_pages, pause=0)
    eq(result.total, 2423, "общее число записей прочитано")
    eq(result.pages_read, 2, "прочитаны обе страницы")
    eq(len(result.companies), 3, "собраны все компании")
    eq(calls, [1, 2], "запросы шли по порядку страниц")

    # 4. Потолок останавливает пагинацию: лишние запросы не делаются.
    calls.clear()

    def fetch_limited(query, page):
        calls.append(page)
        return {"rowCount": 100, "data": ROWS[:2]}

    limited = rmsp.search("клининг", pages=5, limit=2, fetch=fetch_limited, pause=0)
    eq(len(limited.companies), 2, "потолок компаний соблюден")
    eq(calls, [1], "после достижения потолка вторая страница не запрошена")

    # 5. Фильтр по региону и городу работает на нашей стороне.
    by_region = rmsp.search("клининг", pages=2, limit=10, region_code="66",
                            fetch=fetch_two_pages, pause=0)
    eq([c.inn for c in by_region.companies], ["665812345678"],
       "фильтр по коду региона оставил одну компанию")
    by_city = rmsp.search("клининг", pages=2, limit=10, city="москва",
                          fetch=fetch_two_pages, pause=0)
    eq([c.inn for c in by_city.companies], ["7701234567"],
       "фильтр по городу не зависит от регистра")
    empty_region = rmsp.search("клининг", pages=2, limit=10, region_code="99",
                               fetch=fetch_two_pages, pause=0)
    eq(empty_region.companies, [], "нет компаний в чужом регионе")
    truthy(empty_region.notes, "пустой фильтр объяснен")

    # 6. Пустой запрос не ходит в сеть.
    def fetch_never(query, page):
        raise AssertionError("сеть не должна вызываться при пустом запросе")

    blank = rmsp.search("   ", fetch=fetch_never)
    eq(blank.companies, [], "пустой запрос не дает компаний")
    truthy(blank.notes, "пустой запрос объяснен")

    # 7. Сбой портала не роняет прогон.
    def fetch_broken(query, page):
        raise RuntimeError("реестр ответил 503")

    broken = rmsp.search("клининг", fetch=fetch_broken, pause=0)
    eq(broken.companies, [], "сбой не дает компаний")
    truthy(any("недоступен" in note for note in broken.notes), "сбой назван в примечаниях")

    # 8. Ничего не найдено: это отдельный факт.
    nothing = rmsp.search("нетакойниши", fetch=lambda q, p: {"rowCount": 0, "data": []},
                          pause=0)
    eq(nothing.companies, [], "пустая выдача не дает компаний")
    truthy(any("ничего нет" in note for note in nothing.notes),
           "отсутствие записей объяснено")

    # 9. Подсказка по ОКВЭД и фильтр по префиксу.
    eq(rmsp.okved_for("клининговые услуги"), ("81.21", "81.22", "81.29"),
       "ОКВЭД клининга узнан")
    eq(rmsp.okved_for("продажа слоников"), (), "неизвестная ниша без подсказки")
    filtered = rmsp.filter_by_okved(companies, ("81.21",))
    eq([c.inn for c in filtered], ["7701234567", "665812345678"],
       "фильтр по префиксу ОКВЭД оставил уборку")
    eq(rmsp.filter_by_okved(companies, ()), companies,
       "без кодов фильтр ничего не отбрасывает")

    # 10. Пары для прогона: домена нет, ИНН настоящий.
    pairs = rmsp.to_pairs(rmsp.MspResult(companies=companies))
    eq(len(pairs), 3, "каждая компания стала парой")
    signal, profile = pairs[0]
    eq(signal.inn, "0100013420", "ИНН перенесен в сигнал")
    eq(signal.company, "Все для клининга", "название перенесено")
    eq(profile.domain, "", "домена у компании из реестра нет")
    eq(signal.strength, "registry", "источник помечен как реестр")

    print(f"\nвсе проверки пройдены ({checks})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
