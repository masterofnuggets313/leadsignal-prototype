#!/usr/bin/env python3
"""Офлайн-тесты разбора Telegram-ссылок. Без сети.

    python -m tests.test_telegram

Главное, что здесь проверяется, — что мы НЕ принимаем за контакт:
приглашения в приватные группы, телефонные ссылки и служебные пути.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from leadgen.sources import is_generic_email  # noqa: E402
from leadgen.telegram import classify, extract, looks_like_company  # noqa: E402

# (ссылка, ожидаемый вид, ожидаемое значение)
CASES = [
    # Нормальные каналы и люди.
    ("https://t.me/addonehr", "company", "addonehr"),
    ("https://t.me/shamilahmadullin", "company", "shamilahmadullin"),
    ("https://t.me/synergyunivers/", "company", "synergyunivers"),
    ("t.me/toppkadr", "company", "toppkadr"),
    ("https://telegram.me/zemlya_m_o", "company", "zemlya_m_o"),
    ("https://t.me/durov?single", "company", "durov"),
    ("@toppkadr", "company", "toppkadr"),
    ("пишите в @addonehr", "company", "addonehr"),
    # Боты — отдельный вид: это не канал и не человек.
    ("https://t.me/zemlyamo_bot", "bot", "zemlyamo_bot"),
    # Приглашения в приватные группы: проверить нельзя.
    ("https://t.me/+jJ-mF9q_6CI2ZWYy", "invite", ""),
    ("https://t.me/+79639968124", "invite", ""),
    ("https://t.me/joinchat/AAAAAE", "reserved", ""),
    # Телефонная ссылка — это персональные данные, мы их не храним.
    ("https://t.me/79639968124", "phone", ""),
    # Служебные пути t.me — не контакты.
    ("https://t.me/share/url?url=x", "reserved", ""),
    ("https://t.me/addstickers/pack", "reserved", ""),
    ("https://t.me/s/durov", "reserved", ""),
    # Мусор.
    ("не ссылка", "reserved", ""),
    ("", "reserved", ""),
    ("https://example.com/durov", "reserved", ""),
]

# Слишком короткие и слишком длинные хендлы Telegram не разрешает.
LENGTH_BAD = ["https://t.me/ab", "https://t.me/" + "a" * 33]


def main() -> int:
    checks: list[tuple[str, bool]] = []

    print("[классификация ссылок]")
    for raw, want_kind, want_value in CASES:
        got_kind, got_value = classify(raw)
        ok = got_kind == want_kind and got_value == want_value
        checks.append((f"{raw[:44]:44} → {want_kind}", ok))
        if not ok:
            print(f"    ФАКТ: {got_kind}:{got_value!r}, ждали {want_kind}:{want_value!r}")

    print("\n[длина хендла]")
    for raw in LENGTH_BAD:
        kind, _ = classify(raw)
        checks.append((f"{raw[:44]:44} → отброшен", kind == "reserved"))

    print("\n[извлечение из списка]")
    found = extract(["https://t.me/addonehr", "https://t.me/+abc", "https://t.me/zemlyamo_bot"])
    checks.append(("приглашение не попало в список", "+abc" not in found))
    checks.append(("канал и бот попали", found == ["addonehr", "zemlyamo_bot"]))
    checks.append(("порядок сохранён", extract("a @onechan b @twochan") == ["onechan", "twochan"]))

    print("\n[атрибуция канала компании]")
    # Домен — самый сильный признак.
    checks.append(("add-one.ru ↔ addonehr", looks_like_company("addonehr", "AddOne", "add-one.ru")))
    # Название кириллицей без пробелов.
    checks.append(("Земля МО ↔ zemlya_m_o", looks_like_company("zemlya_m_o", "Земля МО", "zemlyamo.ru")))
    # Название латиницей.
    checks.append(("Земля МО ↔ zemlyamo", looks_like_company("zemlyamo", "Земля МО", "")))
    # Чужой канал не приписываем: иначе «Лидер Продаж» подтянет канал про продажи.
    checks.append(("Лидер Продаж ↮ salesblog", not looks_like_company("salesblog", "Лидер Продаж", "tophunters.ru")))
    checks.append(("пустой хендл", not looks_like_company("", "X", "x.ru")))

    print("\n[общие адреса компании]")
    for value in ["info@aquadrenag.ru", "sales@hoff.ru", "cadr.t@yandex.ru",
                  "addonehr@mail.ru", "hr@stockmann.ru", "zakaz@ltk.ru"]:
        checks.append((f"{value} → общий", is_generic_email(value)))
    for value in ["a.usanov@pereezd.ru", "petrov@nord-tex.ru", "director@miel.ru",
                  # Короткие маркеры pr и hr не должны ловить фамилии: раньше
                  # prokhorov@ и hrustalev@ получали подпись «общий адрес»
                  # и уходили вниз сортировки, хотя это личные ящики.
                  "prokhorov@stroy.ru", "promyshlennikov@ural.ru",
                  "hrustalev@nord.ru", "infotech@mail.ru"]:
        checks.append((f"{value} → личный", not is_generic_email(value)))

    print("\n[поиск людей: запрос без отчества]")
    # В Telegram отчества в имени не держат. Запрос «Шуляк Сергей Александрович»
    # давал ноль на живой выдаче, а «Шуляк Сергей» — четыре аккаунта.
    from leadgen import telegram_userbot as tu

    captured: list[str] = []

    async def fake_search(query, limit=20):
        captured.append(query)
        return [
            {"username": "Sergey_Shulyak", "first_name": "Сергей", "last_name": "Шуляк", "bio": ""},
            {"username": "other", "first_name": "Иван", "last_name": "Петров", "bio": ""},
        ]

    original_search = tu._search_async
    original_available = tu.available
    tu._search_async = fake_search
    tu.available = lambda refresh=False: (True, "тест")
    try:
        found = tu.find_candidates("Шуляк Сергей Александрович", "DSM Group", "dsm.ru")
    finally:
        tu._search_async = original_search
        tu.available = original_available

    checks.append(("запрос без отчества", captured and captured[0] == "Шуляк Сергей"))
    checks.append(("совпадение ФИО найдено", len(found) == 1))
    checks.append(("уровень name_only", bool(found) and found[0]["level"] == "name_only"))
    checks.append(("чужое имя отброшено", all(c["username"] != "other" for c in found)))

    print("\n[поиск людей: подтверждение компанией]")

    async def fake_search_bio(query, limit=20):
        return [
            {
                "username": "dir",
                "first_name": "Александр",
                "last_name": "Ушаков",
                "bio": "генеральный директор НОРДТЕКС",
            }
        ]

    tu._search_async = fake_search_bio
    tu.available = lambda refresh=False: (True, "тест")
    try:
        found2 = tu.find_candidates("Ушаков Александр Александрович", "НОРДТЕКС", "nord-tex.ru")
        strict = tu.find_person("Ушаков Александр Александрович", "НОРДТЕКС", "nord-tex.ru")
        # Без упоминания компании строгий поиск обязан вернуть None.
        tu._search_async = fake_search
        strict_none = tu.find_person("Шуляк Сергей Александрович", "DSM Group", "dsm.ru")
    finally:
        tu._search_async = original_search
        tu.available = original_available

    checks.append(("био с компанией → confirmed", bool(found2) and found2[0]["level"] == "confirmed"))
    checks.append(("find_person отдаёт подтверждённого", bool(strict)))
    checks.append(("find_person не отдаёт тёзку", strict_none is None))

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
