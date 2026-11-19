#!/usr/bin/env python3
"""Офлайн-тесты разбора соцсетей и логики отбора кандидатов userbot'ом. Без сети.

    python -m tests.test_social

Проверяем главное: что служебные пути не считаются профилями, что ссылка
внутри JSON находится, и что однофамилец не принимается за ЛПР.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from leadgen import social  # noqa: E402
from leadgen.telegram_userbot import company_mentioned, name_matches  # noqa: E402

# (ссылка, сеть, логин)
CASES = [
    ("https://vk.com/durov", "vk", "durov"),
    ("https://vk.com/aquadrenag", "vk", "aquadrenag"),
    ("vk.com/hoffru", "vk", "hoffru"),
    ('"sameAs": ["https://vk.com/aquadrenag"]', "vk", "aquadrenag"),
    ("https://github.com/torvalds", "github", "torvalds"),
    ("https://habr.com/ru/users/admin/", "habr", "admin"),
    ("https://habr.com/users/admin", "habr", "admin"),
    ("https://www.linkedin.com/in/williamhgates", "linkedin", "williamhgates"),
    ("https://x.com/elonmusk", "x", "elonmusk"),
    ("https://dzen.ru/id/abc123", "dzen", "abc123"),
    ("https://tenchat.ru/ivanov", "tenchat", "ivanov"),
]

# Служебные пути и мусор: профилями не считаются.
NOT_PROFILES = [
    "https://vk.com/wall-123_45",
    "https://vk.com/share.php?u=x",
    "https://vk.com/video/@club1",
    "https://vk.com/rtrg?p=VK-RTRG-123",
    # На stockmann.ru в разметке нашлась обычная ссылка на скрипт.
    "https://vk.com/js",
    "https://vk.com/css",
    # id виджета Дзена, а не канал.
    "https://dzen.ru/61152d1b4688510c213054df",
    "https://github.com/orgs/telegram",
    "https://github.com/features",
    "https://x.com/intent/tweet",
    "https://t.me/durov",
    "https://ok.ru/video/123",
    "просто текст",
    "",
]

# Домен внутри другого домена — не профиль. На живой выборке `yandex.com/maps`
# распознался как `x.com/maps`, а `blok.ru` распознался бы как `ok.ru`.
NOT_PROFILES_BY_SUBSTRING = [
    "https://yandex.com/maps/org/tenet_peleton/123",
    "https://blok.ru/company",
    "https://market.yandex.ru/product/1",
]


def main() -> int:
    checks: list[tuple[str, bool]] = []

    print("[разбор ссылок]")
    for raw, want_net, want_handle in CASES:
        got = social.classify(raw)
        ok = got == (want_net, want_handle)
        checks.append((f"{raw[:42]:42} → {want_net}", ok))
        if not ok:
            print(f"    ФАКТ: {got}")

    print("\n[служебные пути]")
    for raw in NOT_PROFILES:
        got = social.classify(raw)
        checks.append((f"{raw[:42]:42} → отброшено", got == ("", "")))
        if got != ("", ""):
            print(f"    ФАКТ: {got}")

    print("\n[домен внутри домена]")
    for raw in NOT_PROFILES_BY_SUBSTRING:
        got = social.classify(raw)
        checks.append((f"{raw[:42]:42} → отброшено", got == ("", "")))
        if got != ("", ""):
            print(f"    ФАКТ: {got}")

    print("\n[извлечение из текста]")
    html = '{"sameAs":["https://vk.com/hoffru","https://t.me/hoff"]} vk.com/second'
    found = social.extract(html)
    checks.append(("vk найден внутри JSON", ("vk", "hoffru") in found))
    checks.append(("второй vk найден", ("vk", "second") in found))
    checks.append(("t.me не попал в соцсети", all(n != "telegram" for n, _ in found)))
    checks.append(("дублей нет", len(found) == len(set(found))))

    print("\n[адреса профилей]")
    checks.append(("habr", social.profile_url("habr", "admin") == "https://habr.com/ru/users/admin/"))
    checks.append(("linkedin", social.profile_url("linkedin", "x") == "https://www.linkedin.com/in/x"))
    checks.append(("github", social.profile_url("github", "x") == "https://github.com/x"))
    checks.append(("vk", social.profile_url("vk", "x") == "https://vk.com/x"))
    # Домен нельзя выводить из названия сети: ok.com и tenchat.com не существуют,
    # а ссылка на них уходит в никуда.
    checks.append(("ok.ru", social.profile_url("ok", "x") == "https://ok.ru/x"))
    checks.append(("tenchat.ru", social.profile_url("tenchat", "x") == "https://tenchat.ru/x"))
    checks.append(("dzen.ru", social.profile_url("dzen", "x") == "https://dzen.ru/x"))

    print("\n[логин похож на человека]")
    checks.append(("ipetrov ↔ Иван Петров", social.matches_person("vk", "ipetrov", "Иван Петров")))
    checks.append(("petrov.ivan ↔ Иван Петров", social.matches_person("vk", "petrov.ivan", "Иван Петров")))
    # Короткое совпадение по имени не должно приклеивать чужой профиль.
    checks.append(("ivanov ↮ Иван Петров", not social.matches_person("vk", "ivanov", "Иван Петров")))
    checks.append(("random ↮ Иван Петров", not social.matches_person("vk", "random", "Иван Петров")))
    checks.append(("пустой логин", not social.matches_person("vk", "", "Иван Петров")))

    print("\n[логин похож на компанию]")
    checks.append(("hoff.ru ↔ hoffru", social.matches_company("vk", "hoffru", "Hoff", "hoff.ru")))
    checks.append(("землямо ↔ zemlyamo", social.matches_company("vk", "zemlyamo", "Земля МО", "zemlyamo.ru")))
    checks.append(("чужой ↮", not social.matches_company("vk", "salesblog", "Лидер Продаж", "tophunters.ru")))
    # Бренд не совпадает с доменом целиком, но совпадает по началу.
    checks.append((
        "synergyunivers ↔ СИНЕРГИЯ",
        social.matches_company("telegram", "synergyunivers", "СИНЕРГИЯ", "synergyteam.ru"),
    ))
    # Партнёрская ссылка на сайте компании: помечается, но не выдаётся за свою.
    checks.append((
        "hflabs ↮ Целиком Диджитал",
        not social.matches_company("github", "hflabs", "Целиком Диджитал", "celicom.ru"),
    ))
    checks.append((
        "пометка для чужого профиля",
        bool(social.attribution_note("github", "hflabs", "Целиком Диджитал", "celicom.ru")),
    ))
    checks.append((
        "свой профиль без пометки",
        social.attribution_note("vk", "hoffru", "Hoff", "hoff.ru") == "",
    ))

    print("\n[сигнатуры проверок]")
    # Регрессия: пайплайн ждёт тройку (сила, пояснение, подпись).
    # Однажды check_social вернул пару — и восемь компаний из десяти молча
    # остались без контактов. LinkedIn проверяется без сети: он всегда
    # отвечает «не проверяется».
    from leadgen import verify

    for network in ("linkedin", "tenchat", "x"):
        result = verify.check_social(network, "someone")
        checks.append((f"check_social({network}) → тройка", len(result) == 3))
    checks.append(("social.check → тройка", len(social.check("linkedin", "x")) == 3))

    print("\n[userbot: отбор кандидата]")
    checks.append(("Иван Петров ↔ Иван Петров", name_matches("Иван Петров", "Иван", "Петров")))
    checks.append(("Пётр Петров ↮ Иван Петров", not name_matches("Иван Петров", "Пётр", "Петров")))
    checks.append(("одно имя мало", not name_matches("Иван Петров", "Иван", "")))
    checks.append(("пустое ФИО", not name_matches("", "Иван", "Петров")))
    checks.append(
        ("био с компанией",
         company_mentioned("Директор по продажам, Hoff", "Hoff", "hoff.ru"))
    )
    checks.append(
        ("био с доменом",
         company_mentioned("работаю в hoff.ru", "Хофф", "hoff.ru"))
    )
    checks.append(("био без компании", not company_mentioned("люблю котиков", "Hoff", "hoff.ru")))
    checks.append(("пустое био", not company_mentioned("", "Hoff", "hoff.ru")))

    # --- Подтверждение профиля по содержимому ------------------------------
    # Логин ничего не доказывает. Настоящий пример: vk.com/ushalmusic —
    # «Ушаков Александр Александрович», музыкант из Лесозаводска 1994 года.
    # Он существует, имя совпадает, но к НОРДТЕКСу отношения не имеет.
    musician = (
        "Ushal - (настоящее имя Ушаков Александр Александрович, родился 16 июля "
        "1994 года в городе Лесозаводск Приморского края) Друзья 12 "
        "Фотографии Видео Аудиозаписи Стена Подписчики "
        "запись запись запись запись запись запись запись запись "
        "запись запись запись запись запись запись запись запись "
        "запись запись запись запись запись запись запись запись"
    )

    print("\n[профиль называет человека]")
    checks.append(("полное ФИО", social.mentions_person(musician, "Ушаков Александр Александрович")))
    checks.append(("без отчества", social.mentions_person(musician, "Ушаков Александр")))
    checks.append(("другое имя ↮", not social.mentions_person(musician, "Ушаков Пётр Сергеевич")))
    checks.append(("чужая страница ↮", not social.mentions_person("Иван Петров, продажи", "Ушаков Александр")))
    checks.append(("латиница", social.mentions_person("Aleksandr Ushakov, CTO", "Ушаков Александр")))
    checks.append(("пустой текст ↮", not social.mentions_person("", "Ушаков Александр")))

    print("\n[профиль называет компанию]")
    checks.append(("по домену", social.mentions_company("пишите на nord-tex.ru", "НОРДТЕКС", "nord-tex.ru")))
    checks.append(
        ("по словоформе",
         social.mentions_company(
             "Шамиль Ахмадуллин | УмноШкола",
             "Детский центр Шамиля Ахмадуллина",
             "shamil-ahmadullin.ru",
         ))
    )
    checks.append(("чужая компания ↮", not social.mentions_company("УмноШкола, курсы", "НОРДТЕКС", "nord-tex.ru")))
    checks.append(("пустой текст ↮", not social.mentions_company("", "НОРДТЕКС", "nord-tex.ru")))

    print("\n[сообщество или человек]")
    checks.append((
        "сообщество",
        social.profile_kind("Шамиль Ахмадуллин 225,1K подписчиков Образовательное сообщество") == "group",
    ))
    checks.append(("человек", social.profile_kind("Ushal родился 16 июля 1994, Друзья 12") == "person"))
    checks.append(("неизвестно", social.profile_kind("ВКонтакте") == "unknown"))

    print("\n[подтверждение по тексту профиля]")
    original = social.profile_text
    try:
        # Однофамилец: имя есть, компании нет — личным каналом не становится.
        social.profile_text = lambda *a, **k: (200, musician)
        result = social.confirm_profile(
            "vk", "ushalmusic", "Ушаков Александр Александрович", "НОРДТЕКС", "nord-tex.ru"
        )
        checks.append(("однофамилец ↮", not result["confirmed"]))
        checks.append(("причина названа", "компания не упомянута" in result["note"]))

        # Сообщество с именем основателя — канал компании, а не личный контакт.
        social.profile_text = lambda *a, **k: (
            200,
            "Шамиль Ахмадуллин 225,1K подписчиков Образовательное сообщество "
            "для детей и родителей " + "пост " * 80,
        )
        result = social.confirm_profile(
            "vk", "shamilahmadullin", "Шамиль Ахмадуллин",
            "Детский центр Шамиля Ахмадуллина", "shamil-ahmadullin.ru",
        )
        checks.append(("сообщество ↮ личный канал", not result["confirmed"] and result["kind"] == "group"))

        # Человек и компания в одном профиле — вот это подтверждённый канал.
        social.profile_text = lambda *a, **k: (
            200,
            "Ушаков Александр Александрович, генеральный директор НОРДТЕКС. "
            "Друзья 5 " + "запись " * 80,
        )
        result = social.confirm_profile(
            "vk", "ushakov", "Ушаков Александр Александрович", "НОРДТЕКС", "nord-tex.ru"
        )
        checks.append(("человек + компания → подтверждён", result["confirmed"]))
        checks.append(("цитата есть", bool(result["quote"])))

        # Профиль не прочитан — не подтверждаем и не делаем вид, что проверили.
        social.profile_text = lambda *a, **k: (0, "")
        result = social.confirm_profile("vk", "x", "Ушаков Александр", "НОРДТЕКС", "nord-tex.ru")
        checks.append(("не прочитан ↮", not result["confirmed"]))
        checks.append(("честная причина", "не прочитан" in result["note"]))
    finally:
        social.profile_text = original

    print("\n[цитата вокруг имени]")
    quote = social.quote_around(musician, ["Ушаков", "Лесозаводск"], width=60)
    checks.append(("цитата содержит имя", "Ушаков" in quote or "Лесозаводск" in quote))

    print("\n[канал компании: отсев шума по тексту]")
    from leadgen.pipeline import _company_social_is_noise

    # Прочитан целиком, компании нет — шум (автор библиотеки, ссылка на скрипт).
    checks.append((
        "прочитан, компании нет → шум",
        _company_social_is_noise(
            {"status": 200, "reliable": True, "company_match": False, "kind": "unknown"}
        ),
    ))
    checks.append((
        "сообщество остаётся",
        not _company_social_is_noise(
            {"status": 200, "reliable": True, "company_match": False, "kind": "group"}
        ),
    ))
    checks.append((
        "компания упомянута → остаётся",
        not _company_social_is_noise(
            {"status": 200, "reliable": True, "company_match": True, "kind": "person"}
        ),
    ))
    # Каркас страницы вместо содержимого ничего не доказывает: ссылку
    # опубликовала сама компания, и выбрасывать её нельзя.
    checks.append((
        "недостоверное чтение не повод выбрасывать",
        not _company_social_is_noise(
            {"status": 200, "reliable": False, "company_match": False, "kind": "unknown"}
        ),
    ))
    checks.append(("не прочитан → остаётся", not _company_social_is_noise({"status": 0, "size": 0})))
    checks.append(("пусто → остаётся", not _company_social_is_noise(None)))

    print("\n[страница прочитана или отдала каркас]")
    shell = "ВКонтакте Регистрация Войти Регистрация Поиск Очистить поле Найти " * 8
    checks.append(("каркас VK ↮", not social.read_is_reliable("vk", shell)))
    checks.append((
        "страница сообщества VK ✓",
        social.read_is_reliable(
            "vk", "Шамиль Ахмадуллин | УмноШкола 225,1K подписчиков Подписаться " * 5
        ),
    ))
    checks.append(("слишком короткий текст ↮", not social.read_is_reliable("vk", "подписчиков")))
    checks.append(("сеть без маркеров ✓", social.read_is_reliable("linkedin", "x" * 400)))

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
