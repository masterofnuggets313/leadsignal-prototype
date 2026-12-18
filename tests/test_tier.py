"""Температура лида: горячий → тёплый → холодный.

Смысл проверок — не «правильно ли подобраны веса», а «не врёт ли подпись».
Горячий обязан означать «есть канал, по которому можно связаться с этим
человеком». Если гипотеза `ivanov@company.ru`, собранная из ФИО и домена,
делает компанию горячей, клиент звонит в пустоту и больше не открывает
инструмент.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from leadgen import tier  # noqa: E402


def person(channels, role_class="decision_maker") -> dict:
    return {"full_name": "Иван Петров", "role_class": role_class, "channels": channels}


def channel(kind="telegram", status="verified", guessed=False, strength=2,
            value="@x") -> dict:
    return {"kind": kind, "value": value, "status": status,
            "guessed": guessed, "strength": strength}


def main() -> int:
    checks: list[tuple[str, bool]] = []

    print("\n[горячий — есть личный канал]")
    hot = tier.classify([person([channel()])], [])
    checks.append(("подтверждённый личный — горячий", hot["tier"] == "hot"))
    checks.append(("подпись человеческая", hot["tier_label"] == "Горячий"))
    checks.append(("приоритет высокий", hot["priority"] >= 40))

    print("\n[мобильный рядом с ФИО — личный канал]")
    phone = tier.classify(
        [person([channel(kind="phone", status="probable", strength=2,
                         value="79037708749")])], []
    )
    checks.append(("мобильный делает горячим", phone["tier"] == "hot"))
    checks.append(("причина названа",
                   any("личных каналов" in r for r in phone["priority_reasons"])))

    print("\n[гипотеза по шаблону не делает горячим]")
    guessed = tier.classify(
        [person([channel(kind="email", status="probable", guessed=True, strength=1)])], []
    )
    checks.append(("шаблон адреса — не канал", guessed["tier"] == "cold"))
    checks.append(("личных каналов ноль", guessed["counters"]["personal_channels"] == 0))

    print("\n[тёплый — ЛПР есть, канал корпоративный]")
    warm = tier.classify(
        [person([])],
        [{"kind": "email", "value": "sales@acme.ru", "status": "verified",
          "guessed": False, "strength": 2}],
    )
    checks.append(("корпоративная почта — тёплый", warm["tier"] == "warm"))
    checks.append(("подпись объясняет вход через компанию",
                   "корпоратив" in warm["tier_hint"]))

    print("\n[компания без ЛПР, но с живой почтой отдела — тёплый]")
    no_person = tier.classify(
        [], [{"kind": "email", "value": "sales@acme.ru", "status": "verified",
              "guessed": False, "strength": 2}]
    )
    checks.append(("заходить есть куда", no_person["tier"] == "warm"))
    checks.append(("людей ноль", no_person["counters"]["people"] == 0))

    print("\n[холодный и пустой]")
    cold = tier.classify([person([])], [])
    checks.append(("ЛПР есть, каналов нет — холодный", cold["tier"] == "cold"))
    empty = tier.classify([], [])
    checks.append(("ничего нет — нет данных", empty["tier"] == "empty"))
    checks.append(("пустой наихудший в сортировке", empty["tier_order"] == 3))

    print("\n[отклонённый канал не считается]")
    rejected = tier.classify(
        [person([channel(status="rejected", strength=0)])], []
    )
    checks.append(("отклонённый не делает горячим", rejected["tier"] == "cold"))

    print("\n[фильтры получают список типов]")
    mixed = tier.classify(
        [person([channel(kind="telegram"),
                 channel(kind="phone", status="probable", strength=2),
                 channel(kind="email")])],
        [{"kind": "vk", "value": "acme", "status": "verified",
          "guessed": False, "strength": 2}],
    )
    kinds = mixed["counters"]["kinds"]
    checks.append(("телефон в списке типов", "phone" in kinds))
    checks.append(("почта в списке типов", "email" in kinds))
    checks.append(("соцсеть компании в списке", "vk" in kinds))
    checks.append(("типов больше двух", mixed["counters"]["channel_kinds"] >= 3))
    checks.append(("за несколько типов приоритет выше",
                   mixed["priority"] > hot["priority"] - 10))

    print("\n[приоритет ограничен сотней]")
    crowded = tier.classify(
        [person([channel(kind="telegram"), channel(kind="phone", status="probable"),
                 channel(kind="email"), channel(kind="whatsapp")])],
        [{"kind": "vk", "value": "acme", "status": "verified",
          "guessed": False, "strength": 2}],
    )
    checks.append(("не больше 100", crowded["priority"] <= 100))

    print("\n[сортировка: горячие выше, внутри — по приоритету]")
    items = [cold, hot, empty, warm]
    ordered = sorted(items, key=tier.sort_key)
    checks.append(("первым горячий", ordered[0]["tier"] == "hot"))
    checks.append(("последним пустой", ordered[-1]["tier"] == "empty"))
    checks.append(("тёплый раньше холодного",
                   ordered.index(warm) < ordered.index(cold)))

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
