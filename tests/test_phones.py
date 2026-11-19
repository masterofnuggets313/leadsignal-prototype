"""Проверки разбора телефонов.

Главное, что здесь фиксируется: городские номера и 8-800 отбрасываются до
запроса к Telegram. Аккаунт в Telegram привязан к мобильному, поэтому
`+7 495 ...` не может дать профиль, а каждый лишний запрос — это риск
ограничения на аккаунте userbot'а.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from leadgen import phones  # noqa: E402


def main() -> int:
    checks: list[tuple[str, bool]] = []

    print("[нормализация]")
    cases = {
        "+7 999 123-45-67": "79991234567",
        "8 (999) 123-45-67": "79991234567",
        "89991234567": "79991234567",
        "9991234567": "79991234567",
        "+375 29 123-45-67": "375291234567",
        # Городские и бесплатные линии в Telegram не встречаются.
        "+7 495 123-45-67": "",
        "8 800 555-35-35": "",
        "+7 812 123-45-67": "",
        "просто текст": "",
        "": "",
    }
    for raw, want in cases.items():
        got = phones.normalize(raw)
        checks.append((f"{raw!r} → {want!r}", got == want))

    print("\n[извлечение со страницы]")
    text = (
        "Звоните: +7 (903) 770-87-49, отдел продаж 8 916 000-11-22. "
        "Горячая линия 8 800 100-20-30, офис в Москве +7 495 777-88-99."
    )
    found = phones.extract(text, ["tel:+79037708749", "tel:88001002030"])
    checks.append(("найдено два мобильных", len(found) == 2))
    checks.append(("первый — из tel-ссылки", found[0] == "79037708749"))
    checks.append(("городской отброшен", all(not f.startswith("7495") for f in found)))
    checks.append(("8-800 отброшен", all(not f.startswith("7800") for f in found)))
    checks.append(("дублей нет", len(found) == len(set(found))))

    print("\n[человеческий вид]")
    checks.append(("формат +7", phones.pretty("79037708749") == "+7 903 770-87-49"))
    checks.append(("иностранный", phones.pretty("375291234567") == "+375291234567"))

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
