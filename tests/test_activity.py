"""Проверки hh-маркера активности: совпадение названия и сводка."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from leadgen import activity, hh  # noqa: E402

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
    # 1. Совпадение названий.
    eq(activity.match_score("585, Золотой", "585, Золотой"), 1.0, "точное название — 1.0")
    truthy(activity.match_score("Строй-Дос", "Другой Строй") < 1.0, "частичное совпадение меньше 1")
    eq(activity.match_score("", "Что-то"), 0.0, "пустое название — 0")

    # 2. Сводка без данных.
    truthy("не найдено" in activity.summary(None), "пустая активность — честный текст")

    # 3. Сводка по данным.
    text = activity.summary({"company": "585, Золотой", "vacancies": 26, "roles": ["Менеджер по продажам", "Кассир"]})
    truthy("26" in text and "Менеджер по продажам" in text, "в сводке есть число вакансий и роли")

    # 4. hh_activity выбирает лучшего кандидата и отсекает чужих.
    original = hh.hiring_signals

    class Sig:
        def __init__(self, company, vacancies, roles):
            self.company = company
            self.vacancies = vacancies
            self.roles = roles

    try:
        hh.hiring_signals = lambda text, area=0, pages=1: [
            Sig("Другая контора", 5, ["Курьер"]),
            Sig("585, Золотой", 26, ["Менеджер по продажам"]),
        ]
        info = activity.hh_activity("585, Золотой")
        truthy(info is not None, "компания найдена на hh")
        eq(info["vacancies"], 26, "взята вакансия совпавшей компании")

        hh.hiring_signals = lambda text, area=0, pages=1: [Sig("Совсем другое имя", 5, [])]
        eq(activity.hh_activity("585, Золотой"), None, "несовпавшая компания отсекается")
    finally:
        hh.hiring_signals = original

    print(f"\nвсе проверки пройдены ({checks})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
