#!/usr/bin/env python3
"""Офлайн-тесты разбора ЕГРЮЛ-данных. Без сети.

    python -m tests.test_dadata
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from leadgen.dadata import (  # noqa: E402
    Party,
    clean_person_name,
    extract_inn,
    extract_ogrn,
    is_managed_by_org,
    pick_best,
)

NAMES_OK = [
    ("Попкова Светлана Васильевна", "Попкова Светлана Васильевна"),
    ("Усачев Аркадий Анатольевич", "Усачев Аркадий Анатольевич"),
    ("ИП Иванов Иван Иванович", "Иванов Иван Иванович"),
    ("Индивидуальный предприниматель Петров Пётр", "Петров Пётр"),
]

NAMES_BAD = [
    'ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "НОВОЕ РЕШЕНИЕ"',
    'ООО "УПРАВЛЯЮЩАЯ КОМПАНИЯ"',
    "АО Ромашка",
    "",
]


def main() -> int:
    checks: list[tuple[str, bool]] = []

    print("[ФИО руководителя]")
    for raw, want in NAMES_OK:
        got = clean_person_name(raw)
        checks.append((f"{raw[:40]} → {want}", got == want))

    print("\n[юрлицо вместо человека]")
    for raw in NAMES_BAD:
        got = clean_person_name(raw)
        checks.append((f"отсекается: {raw[:40] or '(пусто)'}", got == ""))
    checks.append((
        "управление юрлицом распознаётся",
        is_managed_by_org('ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "НОВОЕ РЕШЕНИЕ"'),
    ))
    checks.append(("ФИО не считается юрлицом", not is_managed_by_org("Усачев Аркадий Анатольевич")))

    print("\n[ИНН со страницы]")
    checks.append(("ИНН 10 цифр", extract_inn("ИНН: 7725377751") == "7725377751"))
    checks.append(("ИНН 12 цифр", extract_inn("ИНН 500100732259") == "500100732259"))
    checks.append(("ИНН с пробелом", extract_inn("ИНН 7725 377751") == ""))
    checks.append(("телефон не ИНН", extract_inn("+7 495 123-45-67") == ""))
    checks.append(("ОГРН", extract_ogrn("ОГРН 1027700132195") == "1027700132195"))

    print("\n[выбор юрлица]")
    one = [Party(inn="1", status="ACTIVE")]
    two = [Party(inn="1", status="ACTIVE"), Party(inn="2", status="ACTIVE")]
    dead = [Party(inn="3", status="LIQUIDATED")]
    checks.append(("один активный — выбран", pick_best(one, "X") is one[0]))
    checks.append(("два активных — не угадываем", pick_best(two, "X") is None))
    checks.append(("ликвидированное не выбирается", pick_best(dead, "X") is None))
    checks.append((
        "город сужает выбор",
        pick_best(
            [Party(inn="1", status="ACTIVE", city="Казань"),
             Party(inn="2", status="ACTIVE", city="Москва")],
            "X", city="Москва",
        ).inn == "2",
    ))

    failed = 0
    for label, ok in checks:
        if not ok:
            failed += 1
        print(f"  {'ok  ' if ok else 'FAIL'}  {label}")

    print()
    if failed:
        print(f"провалено: {failed} из {len(checks)}")
        return 1
    print(f"все проверки пройдены ({len(checks)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
