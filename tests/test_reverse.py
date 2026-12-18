"""Проверки обратного поиска по исходным контактам: телефон→Telegram, почта→ФИО."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "webapp"))

from leadgen import reverse  # noqa: E402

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
    # 1. Нормализация номера.
    eq(reverse.normalize_phone("+7 (999) 123-45-67"), "79991234567", "формат с кодом страны")
    eq(reverse.normalize_phone("8 999 123 45 67"), "79991234567", "восьмёрка заменена на 7")
    eq(reverse.normalize_phone("9991234567"), "79991234567", "10 цифр дополнены семёркой")
    eq(reverse.normalize_phone("12345"), "", "мусор не номер")

    # 2. Совпадение ФИО.
    truthy(reverse.name_matches("Петров Иван Иванович", "Иван Петров"), "имя и фамилия совпали")
    truthy(not reverse.name_matches("Петров Иван Иванович", "Петров"), "одной фамилии мало")
    truthy(not reverse.name_matches("Петров Иван", "Сидоров Пётр"), "чужие люди не совпадают")

    # 3. Владелец почты по локальной части.
    eq(reverse.email_owner("ivan.petrov@alfa.ru", ["Петров Иван"]), "Петров Иван", "почта совпала с ФИО")
    eq(reverse.email_owner("info@alfa.ru", ["Петров Иван"]), None, "общая почта — не личная")
    eq(reverse.email_owner("petrov@alfa.ru", ["Петров Иван"]), None, "одной фамилии в почте мало")

    # 4. lookup_phones: только найденные аккаунты.
    def fake_resolver(numbers):
        return {numbers[0]: {"title": "Иван Петров", "username": "ivan_p"}, numbers[1]: None}

    found = reverse.lookup_phones(["+79991234567", "+79997654321"], resolver=fake_resolver)
    eq(len(found), 1, "возвращаются только найденные аккаунты")
    eq(found["79991234567"]["username"], "ivan_p", "ник аккаунта на месте")

    # 5. Интеграция: _reverse_lookup добавляет гипотезы человеку.
    import runner  # noqa: E402
    from leadgen.models import Channel, Person, Resolution  # noqa: E402

    person = Person(full_name="Петров Иван Иванович", role="Директор",
                    role_class="decision_maker", channels=[])
    resolution = Resolution(company=None, person=person, channels=[], score=0.7,
                            verdict="yes", sources_agree=1)

    class Sig:
        phones = ["+7 (999) 123-45-67"]
        emails = ["ivan.petrov@alfa.ru"]

    original = reverse.lookup_phones
    reverse.lookup_phones = lambda numbers: {
        "79991234567": {"title": "Иван Петров", "username": "ivan_p"}
    }
    try:
        runner._reverse_lookup(resolution, Sig())
    finally:
        reverse.lookup_phones = original

    kinds = {(c.kind, c.source_kind) for c in person.channels}
    truthy(("telegram", "reverse_phone") in kinds, "Telegram найден по номеру и ФИО")
    truthy(("email", "reverse_email") in kinds, "почта сопоставлена с ФИО")
    tg = [c for c in person.channels if c.kind == "telegram"][0]
    eq(tg.value, "@ivan_p", "ник Telegram перенесён")
    truthy(tg.guessed, "канал помечен как гипотеза, а не подтверждённый факт")

    print(f"\nвсе проверки пройдены ({checks})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
