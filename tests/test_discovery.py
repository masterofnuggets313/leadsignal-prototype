"""Проверки поиска компаний: что считается компанией, а что каталогом.

Смысл. Здесь легко получить «много результатов» и ноль пользы: выдача по
запросу «клининговая компания» это на треть каталоги, на треть статьи и лишь
остаток настоящие сайты. Если агрегатор пройдет как компания, прогон потратит
обход сайта на справочник и запишет в базу мусор, который выглядит как лид.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from leadgen import discovery, icp  # noqa: E402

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


# Живая выдача по запросу «клининговая компания Екатеринбург»: каталоги, статья
# и три настоящих сайта. Порядок и состав как в жизни, а не удобный для теста.
HITS = [
    {"url": "https://2gis.ru/ekaterinburg/search/клининг", "title": "Клининг в Екатеринбурге",
     "snippet": "Список компаний"},
    {"url": "https://www.avito.ru/ekaterinburg/predlozheniya_uslug", "title": "Уборка — Авито",
     "snippet": "Объявления"},
    {"url": "https://clean-dom.ru/", "title": "Клининговая компания Чистый Дом — уборка офисов",
     "snippet": "Уборка офисов и помещений в Екатеринбурге"},
    {"url": "https://vc.ru/services/123-kak-vybrat-klining", "title": "Как выбрать клининг",
     "snippet": "Статья"},
    {"url": "https://www.chistota-ural.ru/o-kompanii", "title": "Чистота Урал | О компании",
     "snippet": "Профессиональная уборка с 2011 года"},
    {"url": "https://hh.ru/employer/123", "title": "Вакансии клининговой компании",
     "snippet": "Работа"},
    {"url": "https://pro-uborka.ru/price.pdf", "title": "Прайс", "snippet": "Файл"},
    {"url": "https://clean-dom.ru/contacts", "title": "Контакты — Чистый Дом",
     "snippet": "Дубль того же домена"},
]


def main() -> int:
    # 1. Домен: схема, www, путь, мусор.
    eq(discovery.domain_of("https://www.clean-dom.ru/about"), "clean-dom.ru",
       "домен без схемы, www и пути")
    eq(discovery.domain_of("clean-dom.ru"), "clean-dom.ru", "домен без схемы разобран")
    eq(discovery.domain_of(""), "", "пустая ссылка дает пустой домен")
    eq(discovery.domain_of("mailto:info@clean-dom.ru"), "",
       "почтовая ссылка не считается сайтом")

    # 2. Агрегаторы отсеиваются, компании остаются.
    truthy(discovery.is_aggregator("hh.ru"), "hh.ru это агрегатор")
    truthy(discovery.is_aggregator("ekaterinburg.avito.ru"), "поддомен авито это агрегатор")
    truthy(discovery.is_aggregator("price.pdf"), "pdf это не сайт компании")
    falsy(discovery.is_aggregator("clean-dom.ru"), "обычный домен не агрегатор")
    falsy(discovery.is_aggregator("chistota-ural.ru"), "второй обычный домен не агрегатор")

    # 3. Название из заголовка: разделитель, служебный хвост, короткий заголовок.
    eq(discovery.name_from("Клининговая компания Чистый Дом — уборка офисов", "clean-dom.ru"),
       "Клининговая компания Чистый Дом", "хвост после тире отрезан")
    eq(discovery.name_from("Чистота Урал | О компании", "chistota-ural.ru"),
       "Чистота Урал", "служебный хвост после палки отрезан")
    eq(discovery.name_from("Главная", "clean-dom.ru"), "clean-dom.ru",
       "короткий заголовок заменен доменом")
    eq(discovery.name_from("", "clean-dom.ru"), "clean-dom.ru",
       "пустой заголовок заменен доменом")

    # 4. Разбор выдачи: две компании, остальное отсеяно с причиной.
    found, rejected = discovery.from_results(HITS, "клининговая компания Екатеринбург")
    eq([item.site for item in found], ["clean-dom.ru", "chistota-ural.ru"],
       "в кандидатах только настоящие сайты")
    eq(len(rejected), 6, "шесть ссылок отсеяно")
    truthy(any("агрегатор" in item["why"] for item in rejected), "причина отсева названа")
    truthy(any("домен уже есть" in item["why"] for item in rejected),
           "дубль домена отсеян с причиной")
    truthy(found[0].evidence.startswith("https://clean-dom.ru"),
           "у кандидата сохранена ссылка-основание")
    truthy(found[0].snippet, "у кандидата сохранено описание")
    eq(found[0].query, "клининговая компания Екатеринбург", "у кандидата записан запрос")

    # 5. Пустая выдача не выдает себя за «ничего не найдено».
    empty = discovery.discover(["клининг"], searcher=type("S", (), {"search": staticmethod(lambda q, limit=8: [])})())
    eq(empty.candidates, [], "пустая выдача не дает кандидатов")
    truthy(any("не дал выдачи" in note for note in empty.notes),
           "про пустую выдачу сказано прямо")

    # 6. Выдача из одних каталогов объясняется отдельно.
    class OnlyCatalog:
        @staticmethod
        def search(query, limit=8):
            return [{"url": "https://2gis.ru/x", "title": "Каталог", "snippet": ""},
                    {"url": "https://hh.ru/y", "title": "Вакансии", "snippet": ""}]

    catalog = discovery.discover(["клининг"], searcher=OnlyCatalog())
    eq(catalog.candidates, [], "каталоги не становятся компаниями")
    truthy(any("каталоги" in note for note in catalog.notes),
           "про каталоги в выдаче сказано")

    # 7. Живой поиск: дедупликация между запросами и потолок.
    class TwoQueries:
        @staticmethod
        def search(query, limit=8):
            if "клининг" in query:
                return [{"url": "https://clean-dom.ru/", "title": "Чистый Дом", "snippet": ""}]
            return [{"url": "https://clean-dom.ru/about", "title": "Чистый Дом", "snippet": ""},
                    {"url": "https://chistota-ural.ru/", "title": "Чистота Урал", "snippet": ""}]

    both = discovery.discover(["клининг Екатеринбург", "уборка Екатеринбург"], searcher=TwoQueries())
    eq([item.site for item in both.candidates], ["clean-dom.ru", "chistota-ural.ru"],
       "домен не повторяется между запросами")
    eq(len(both.queries), 2, "оба запроса записаны в результат")

    class Many:
        @staticmethod
        def search(query, limit=8):
            return [{"url": f"https://site{i}.ru/", "title": f"Компания {i}", "snippet": ""}
                    for i in range(20)]

    capped = discovery.discover(["клининг"], limit=5, searcher=Many())
    eq(len(capped.candidates), 5, "потолок кандидатов работает")

    # 8. Ошибка поиска не роняет прогон.
    class Broken:
        @staticmethod
        def search(query, limit=8):
            raise RuntimeError("бэкенд закрылся")

    broken = discovery.discover(["клининг"], searcher=Broken())
    eq(broken.candidates, [], "сбой поиска не дает кандидатов")
    truthy(any("упал" in note for note in broken.notes), "сбой поиска назван в примечаниях")

    # 9. Запросы строятся из портрета и территории.
    portrait = icp.from_description(
        "Сервис холодного обзвона для клининговых компаний, ищем руководителя отдела продаж."
    )
    with_city = discovery.queries_for(portrait, city="Екатеринбург")
    truthy(with_city, "запросы построены")
    truthy(all("Екатеринбург" in query for query in with_city), "город есть в каждом запросе")
    without = discovery.queries_for(portrait)
    truthy(without, "без города запросы тоже строятся")
    falsy(any("Екатеринбург" in query for query in without), "без города его нет в запросах")
    eq(discovery.queries_for(icp.ICP()), [], "пустой портрет не дает запросов")

    # 10. Кандидаты превращаются в пары того же формата, что у остальных
    # источников: прогон не должен знать, откуда пришла компания.
    pairs = discovery.to_pairs(both)
    eq(len(pairs), 2, "каждая компания стала парой")
    signal, profile = pairs[0]
    eq(signal.company, "Чистый Дом", "название перенесено в сигнал")
    eq(profile.domain, "clean-dom.ru", "домен перенесен в профиль")
    eq(profile.site_url, "https://clean-dom.ru", "адрес сайта собран")
    eq(signal.strength, "web", "источник помечен как веб")

    # 11. Представление результата для интерфейса.
    view = both.as_view()
    truthy(view["found"] == 2, "в представлении верное число найденных")
    truthy(isinstance(view["candidates"], list), "кандидаты в виде списка")
    truthy(view["candidates"][0]["site"], "у кандидата в словаре есть домен")

    print(f"\nвсе проверки пройдены ({checks})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
