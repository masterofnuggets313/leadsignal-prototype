"""Проверки портрета клиента: разбор описания и оценка компании.

Смысл. Портрет это вход всей воронки: из него берутся отрасли, роли и поводы.
Если разбор врет, дальше врет все, но выглядит при этом уверенно. Поэтому
проверяется не «функция вернула непустой список», а конкретные отрасли, роли и
полосы размера на живых формулировках из описаний продуктов.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from leadgen import icp  # noqa: E402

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


def main() -> int:
    # 1. Живое описание продукта: клининг, холодный обзвон, средний бизнес.
    text = (
        "Сервис холодного обзвона для клининговых компаний. Ищем руководителя "
        "отдела продаж и коммерческого директора. Работаем со средним бизнесом, "
        "у клиента нет базы и менеджеры не звонят сами."
    )
    portrait = icp.from_description(text, product="Аутсорсинг холодных звонков")

    truthy("Клининг и эксплуатация" in portrait.industries, "отрасль клининга распознана")
    truthy("Руководитель отдела продаж" in portrait.roles, "роль РОПа распознана")
    truthy("Коммерческий директор" in portrait.roles, "роль коммерческого директора распознана")
    eq(portrait.size, "mid", "полоса размера определена как средний бизнес")
    eq(portrait.size_title, "средний бизнес", "у полосы человеческое название")
    truthy("нет базы клиентов" in portrait.pains, "боль про отсутствие базы распознана")
    truthy("менеджеры не звонят" in portrait.pains, "боль про незвонящих менеджеров распознана")
    eq(portrait.product, "Аутсорсинг холодных звонков", "название продукта сохранено")

    # 2. Описание без отраслей честно говорит об этом, а не выдумывает.
    vague = icp.from_description("Помогаем продавать больше.")
    falsy(vague.industries, "расплывчатое описание не дает отраслей")
    truthy(any("отрасль" in note for note in vague.notes), "про нераспознанную отрасль сказано")

    # 3. Стоп-признаки снимают балл: агентство с нужной отраслью не целевой.
    portrait2 = icp.from_description(
        "Сервис для строительных компаний, работаем с застройщиками и подрядчиками."
    )
    truthy("Строительство и недвижимость" in portrait2.industries,
           "отрасль строительства распознана")
    clean_score, _ = icp.fit(portrait2, name="СтройМонтаж", industry="Строительство")
    agency_score, agency_reasons = icp.fit(
        portrait2, name="Рекламное агентство Строй", industry="Строительство"
    )
    truthy(clean_score > agency_score, "стоп-признак снижает пригодность")
    truthy(any("стоп-признак" in reason for reason in agency_reasons),
           "стоп-признак назван в причинах")

    # 4. Совпадение отрасли дает вес, несовпадение объясняется.
    good, good_reasons = icp.fit(portrait, name="ЧистоДом", industry="Клининг")
    bad, bad_reasons = icp.fit(portrait, name="Банк Восток", industry="Финансы")
    truthy(good > bad, "совпадение отрасли поднимает оценку")
    truthy(any("отрасль совпала" in reason for reason in good_reasons),
           "совпадение отрасли объяснено")
    truthy(any("отрасль не совпала" in reason for reason in bad_reasons),
           "несовпадение отрасли объяснено")

    # 5. Размер: попадание и промах.
    mid_ok, mid_reasons = icp.fit(portrait, name="ЧистоДом", industry="Клининг",
                                  employees=200)
    mid_bad, mid_bad_reasons = icp.fit(portrait, name="ЧистоДом", industry="Клининг",
                                       employees=5000)
    truthy(mid_ok > mid_bad, "попадание в полосу размера поднимает оценку")
    truthy(any("размер подходит" in reason for reason in mid_reasons),
           "подходящий размер объяснен")
    truthy(any("размер не подходит" in reason for reason in mid_bad_reasons),
           "неподходящий размер объяснен")

    # 6. Неизвестный размер не наказывает компанию: нет данных, нет вычета.
    unknown, _ = icp.fit(portrait, name="ЧистоДом", industry="Клининг", employees=None)
    eq(unknown, good, "без числа сотрудников оценка не меняется")

    # 7. Пустой портрет не обнуляет компанию с отраслью.
    empty = icp.ICP()
    plain, plain_reasons = icp.fit(empty, name="Ромашка", industry="Логистика")
    truthy(plain > 0, "портрет без отраслей дает ненулевую оценку")
    truthy(any("портрет без отраслей" in reason for reason in plain_reasons),
           "причина ненулевой оценки названа")

    # 8. Оценка не выходит за границы даже при нескольких стоп-признаках.
    for name in ("Агентство государственных закупок Холдинг",):
        value, _ = icp.fit(portrait2, name=name, industry="Строительство", employees=9000)
        truthy(0.0 <= value <= 1.0, "оценка остается в границах от 0 до 1")

    # 9. Запросы для поиска строятся из отраслей и ролей.
    queries = portrait.search_queries()
    truthy(queries, "запросы для поиска непустые")
    truthy(any("Клининг" in query for query in queries), "в запросах есть отрасль")
    truthy(any(portrait.roles[0].lower() in query.lower() for query in queries),
           "в запросах есть отрасль с ролью")
    eq(len(portrait.search_queries(limit=2)), 2, "потолок числа запросов работает")

    # 10. Описание с крупным бизнесом и госзаказчиком дает свои признаки.
    big = icp.from_description(
        "Внедряем системы для крупного бизнеса и холдингов, в том числе для "
        "государственных учреждений, закупки идут через тендер."
    )
    eq(big.size, "enterprise", "крупный бизнес распознан")
    truthy("государственный заказчик" in big.stops, "госзаказчик попал в стоп-признаки")
    truthy("закупают подряд" in big.triggers, "закупка попала в поводы")

    # 11. Регион из описания попадает в портрет.
    regional = icp.from_description("Обзвон для логистических компаний, работаем по Москве.")
    truthy(regional.regions, "регион распознан")
    truthy(any("Москва" in region for region in regional.regions), "Москва в регионах")

    # 12. Представление для интерфейса содержит все разделы.
    view = portrait.as_view()
    for key in ("industries", "roles", "pains", "triggers", "stops", "size_title", "notes"):
        truthy(key in view, f"в представлении есть поле {key}")

    print(f"\nвсе проверки пройдены ({checks})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
