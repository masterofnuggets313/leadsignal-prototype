"""Телефон как канал: личный или общий.

Главная проверка здесь — та, из-за которой телефоны вообще не выводились:
номер в подвале и номер в карточке сотрудника выглядят одинаково, пока не
знаешь, откуда он взят. Приписать общий номер конкретному человеку хуже,
чем не показать ничего: по нему звонят и попадают не туда.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bs4 import BeautifulSoup  # noqa: E402

from leadgen import phones, sources  # noqa: E402

PERSON_PHONE = "+7 903 770-87-49"
COMPANY_PHONE = "+7 495 123-45-67"

PAGE = f"""
<html><body>
  <div class="team">
    <div class="card">
      <h3>Иванов Иван Сергеевич</h3>
      <p>Коммерческий директор</p>
      <a href="tel:{PERSON_PHONE}">{PERSON_PHONE}</a>
      <a href="mailto:ivanov@acme.ru">ivanov@acme.ru</a>
    </div>
    <div class="card">
      <h3>Петров Пётр Петрович</h3>
      <p>Директор по продажам</p>
    </div>
  </div>
  <footer>
    <p>ООО «Акме», Москва</p>
    <a href="tel:{COMPANY_PHONE}">{COMPANY_PHONE}</a>
    <a href="tel:88001002030">8 800 100-20-30</a>
  </footer>
</body></html>
"""


def main() -> int:
    checks: list[tuple[str, bool]] = []

    print("\n[разбор номеров: два набора функций]")
    checks.append(("городской сохранён",
                   phones.extract_any(COMPANY_PHONE) == ["74951234567"]))
    checks.append(("8-800 сохранён",
                   phones.extract_any("8 800 100-20-30") == ["78001002030"]))
    checks.append(("мобильный сохранён",
                   phones.extract_any(PERSON_PHONE) == ["79037708749"]))
    checks.append(("для userbot городской по-прежнему отброшен",
                   phones.extract(COMPANY_PHONE) == []))
    checks.append(("для userbot мобильный остаётся",
                   phones.extract(PERSON_PHONE) == ["79037708749"]))
    checks.append(("подпись «городской»",
                   phones.kind_label("74951234567") == "городской"))
    checks.append(("подпись «мобильный»",
                   phones.kind_label("79037708749") == "мобильный"))
    checks.append(("подпись «8-800»",
                   phones.kind_label("78001002030") == "8-800"))

    print("\n[номер в карточке сотрудника достаётся человеку]")
    soup = BeautifulSoup(PAGE, "html.parser")
    people = sources.extract_people(soup, "https://acme.ru/team")
    checks.append(("люди найдены", len(people) >= 2))
    ivanov = next((p for p in people if "Иванов" in p.full_name), None)
    checks.append(("Иванов найден", ivanov is not None))
    own = [c for c in (ivanov.channels if ivanov else []) if c.kind == "phone"]
    checks.append(("номер привязан к человеку", len(own) == 1))
    checks.append(("номер тот самый", own and own[0].value == "79037708749"))
    checks.append(("сила 2 — номер в блоке", own and own[0].strength == 2))
    checks.append(("причина названа",
                   own and "блоке сотрудника" in own[0].check_note))

    print("\n[общий номер компании не достаётся никому]")
    petrov = next((p for p in people if "Петров" in p.full_name), None)
    checks.append(("Петров найден", petrov is not None))
    checks.append(("у Петрова номера нет",
                   petrov is not None and not [c for c in petrov.channels
                                               if c.kind == "phone"]))

    print("\n[подвал и страница контактов делают номер общим]")
    site = sources.WebsiteSource()
    site._collect_company_channels(soup, "https://acme.ru/team", people)
    checks.append(("номер из подвала — общий",
                   "74951234567" in site.general_phones))
    checks.append(("8-800 из подвала — общий",
                   "78001002030" in site.general_phones))
    checks.append(("личный номер в общие не попал",
                   "79037708749" not in site.general_phones))

    contacts_soup = BeautifulSoup(
        f"""<html><body><div><h3>Иванов Иван Сергеевич</h3>
        <p>Коммерческий директор</p>
        <a href="tel:{PERSON_PHONE}">{PERSON_PHONE}</a></div></body></html>""",
        "html.parser",
    )
    contacts_people = sources.extract_people(contacts_soup, "https://acme.ru/contacts")
    site._collect_company_channels(contacts_soup, "https://acme.ru/contacts", contacts_people)
    checks.append(("на странице контактов номер считается общим",
                   "79037708749" in site.general_phones))

    print("\n[снятие общего номера с сотрудника]")
    site._demote_general_phones(contacts_people)
    left = [c for p in contacts_people for c in p.channels if c.kind == "phone"]
    checks.append(("общий номер снят с человека", left == []))

    print("\n[номер, которого нет в общих, остаётся]")
    site2 = sources.WebsiteSource()
    final = site2._final_people([ivanov]) if ivanov else []
    still = [c for p in final for c in p.channels if c.kind == "phone"]
    checks.append(("личный номер на месте", len(still) == 1))
    checks.append(("он учтён как личный", "79037708749" in site2.person_phones))

    print("\n[пустая страница не ломает разбор]")
    empty = sources.extract_people(BeautifulSoup("<html></html>", "html.parser"),
                                   "https://acme.ru")
    checks.append(("людей нет", empty == []))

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
