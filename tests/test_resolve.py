#!/usr/bin/env python3
"""Проверка логики без сети: паттерны, слияние источников, скоринг, пороги."""
from __future__ import annotations

import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from leadgen.keywords import classify_role  # noqa: E402
from leadgen.models import Channel, Company, Evidence, Person  # noqa: E402
from leadgen.normalize import (  # noqa: E402
    email_patterns,
    find_name_candidates,
    translit,
)
from leadgen.pipeline import load_config  # noqa: E402
from leadgen.resolve import (  # noqa: E402
    build_resolution,
    merge_people,
    same_person,
    score_person,
)

CFG = load_config()
FAILED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if condition:
        print(f"  ok    {name}")
    else:
        print(f"  FAIL  {name}  {detail}")
        FAILED.append(name)


def person(name: str, role: str, sources: list[str], strength: int = 0) -> Person:
    p = Person(
        full_name=name,
        role=role,
        role_class=classify_role(role),
        evidence=[Evidence(s, f"https://example.org/{s}") for s in sources],
    )
    if strength:
        p.channels.append(Channel("telegram", "testuser", "website", "https://example.org", is_valid=True, strength=strength))
    return p


print("\n[нормализация]")
check("транслитерация Пётр → petr", translit("Пётр") == "petr", translit("Пётр"))
check("транслитерация Щукин → schukin", translit("Щукин") == "schukin", translit("Щукин"))

patterns = email_patterns("Иван Петров", "acme.ru")
check("первый паттерн имя.фамилия", patterns[0] == "ivan.petrov@acme.ru", patterns[:2])
check("есть паттерн с инициалом", "ipetrov@acme.ru" in patterns, patterns)

# ЕГРЮЛ отдаёт «Фамилия Имя Отчество» — паттерн не должен перевернуться.
egrul_patterns = email_patterns("Петров Пётр Петрович", "acme.ru")
check(
    "ФИО из ЕГРЮЛ не переворачивается",
    egrul_patterns[0] == "petr.petrov@acme.ru",
    egrul_patterns[:2],
)
check(
    "ФИО с сайта даёт тот же паттерн",
    email_patterns("Пётр Петров", "acme.ru")[0] == "petr.petrov@acme.ru",
    email_patterns("Пётр Петров", "acme.ru")[:2],
)

names = find_name_candidates("Иван Петров — Технический директор")
check("ФИО извлекается из подписи", "Иван Петров" in names, names)

print("\n[роли]")
check("генеральный директор → DM", classify_role("Генеральный директор") == "decision_maker")
check("CTO → DM", classify_role("CTO") == "decision_maker")
check("менеджер по продажам → influencer", classify_role("Менеджер по продажам") == "influencer")
check("пустая роль → unknown", classify_role("") == "unknown")

print("\n[слияние]")
check(
    "Иванов Иван Иванович == Иван Иванов",
    same_person(person("Иванов Иван Иванович", "Директор", []), person("Иван Иванов", "Директор", [])),
)
check(
    "Иван Петров != Иван Сидоров",
    not same_person(person("Иван Петров", "Директор", []), person("Иван Сидоров", "Директор", [])),
)

merged = merge_people(
    [
        person("Петров Пётр Петрович", "Генеральный директор", ["egrul"]),
        person("Пётр Петров", "Основатель", ["website"], strength=2),
    ]
)
check("два источника слились в одного", len(merged) == 1, len(merged))
check("у merged два доказательства", len(merged[0].evidence) == 2, merged[0].evidence)
check("роль из ЕГРЮЛ приоритетнее", merged[0].role == "Генеральный директор", merged[0].role)

print("\n[скоринг]")
one_source = person("Пётр Петров", "Генеральный директор", ["egrul"])
score_one, sources_one, _ = score_person(one_source, CFG)
check("один источник → score ≤ 0.5", score_one <= 0.5, score_one)
check("один источник → sources_agree == 1", sources_one == 1, sources_one)

two_sources = person("Пётр Петров", "Генеральный директор", ["egrul", "website"], strength=2)
score_two, sources_two, _ = score_person(two_sources, CFG)
check("два источника + канал → score ≥ 0.7", score_two >= 0.7, score_two)
check("два источника → sources_agree ≥ 2", sources_two >= 2, sources_two)

weak_role = person("Пётр Петров", "Менеджер", ["egrul", "website"])
score_weak, _, _ = score_person(weak_role, CFG)
check("нерешающая роль снижает score", score_weak < score_two, (score_weak, score_two))

# Заказчик из извещения ЕИС сам публикует ФИО, почту и телефон. Это официальная
# публикация, поэтому потолок за один источник к ней не применяется, а причина
# в карточке должна говорить про публикацию, а не про отсутствие канала.
tender_person = person("Орлова Людмила Сергеевна", "Начальник отдела закупок", ["tender"], strength=3)
score_tender, _, reasons_tender = score_person(tender_person, CFG)
check(
    "сила 3 даёт причину про официальную публикацию",
    "канал из официальной публикации" in reasons_tender,
    reasons_tender,
)
check(
    "карточка закупки не пишет про отсутствие канала",
    "валидного канала нет" not in reasons_tender,
    reasons_tender,
)

# Тот же человек, тот же канал, но источник не официальный: score упирается
# в потолок 0.5. Разница и есть та польза, которую дает primary_sources.
guess_single = person("Пётр Петров", "Начальник отдела закупок", ["website"], strength=3)
score_capped, _, reasons_capped = score_person(guess_single, CFG)
check("неофициальный одиночный источник упирается в потолок", score_capped <= 0.5, score_capped)
check("извещение обходит потолок", score_tender > score_capped, (score_tender, score_capped))

guess_only = person("Пётр Петров", "Генеральный директор", ["website"], strength=2)
_, _, reasons_guess = score_person(guess_only, CFG)
check(
    "догадка без официальной публикации по-прежнему даёт свою причину",
    "канал подтверждён технически" in reasons_guess,
    reasons_guess,
)

print("\n[сборка решения]")
empty = build_resolution(Company(name="Пустая"), [], CFG)
check("нет людей → verdict no", empty.verdict == "no", empty.verdict)
check("нет людей → score 0", empty.score == 0.0, empty.score)

resolution = build_resolution(Company(name="Тест"), [two_sources, weak_role], CFG)
check("выбран лучший кандидат", resolution.person.full_name == "Пётр Петров", resolution.person.full_name)
check("вердикт yes при score ≥ порога", resolution.verdict == "yes", (resolution.verdict, resolution.score))

print()
if FAILED:
    print(f"провалено: {len(FAILED)} — {', '.join(FAILED)}")
    raise SystemExit(1)
print("все проверки пройдены")
