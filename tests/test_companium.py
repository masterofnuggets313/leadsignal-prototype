"""Проверки разбора карточки компании: телефон и почта по ИНН.

Главное, что здесь фиксируется: из карточки берутся только контакты самой
компании. В «Компаниуме» ниже секции «Контакты» идёт блок «Схожие компании»
с чужими номерами, и регулярка по всей странице тащит их в результат. Чужой
телефон хуже отсутствия телефона: по нему звонят не тому и делают вывод, что
продукт врёт.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from leadgen import companium  # noqa: E402

# Карточка как она приходит с сервиса: секция «Контакты», после неё блок
# похожих компаний с посторонними номерами.
CARD = """
<section class="x-section">
<h2 class="h3" id="contacts"><a href="/id/1226600030876/contacts">Контакты</a></h2>
<div class="mb-3">
<span id="copy-contacts-name">ООО &quot;ЭКОЛАЙН-БИЗНЕС&quot;</span><br>
Свердловская область, время в регионе: 21:35
</div>
<div class="row">
<div class="col-12 col-lg-4">
<strong class="fw-bold d-block mb-1">Телефон</strong>
<a rel="nofollow" class="link-black" href="tel:+79826052019">+7 982 605-20-19</a>
</div>
<div class="col-12 col-lg-4">
<strong class="fw-bold d-block mb-1">Электронная почта</strong>
<a target="_blank" href="mailto:hs@eco-line.group">hs@eco-line.group</a>
<strong class="fw-bold d-block mt-3 mb-1">Веб-сайт</strong>
&mdash;
</div>
</div>
</section>

<section class="x-section">
<h2>Схожие компании</h2>
<a href="tel:+79120000000">+7 912 000-00-00</a>
<a href="mailto:other@example.ru">other@example.ru</a>
</section>
"""

# Компания без контактов: прочерк вместо номера.
EMPTY = """
<section class="x-section">
<h2 class="h3" id="contacts">Контакты</h2>
<strong class="fw-bold d-block mb-1">Телефон</strong>
&mdash;
<strong class="fw-bold d-block mb-1">Электронная почта</strong>
&mdash;
<strong class="fw-bold d-block mt-3 mb-1">Веб-сайт</strong>
&mdash;
</section>
"""

# Карточка со своим сайтом: ссылка идёт сразу после заголовка.
WITH_SITE = """
<section class="x-section">
<h2 class="h3" id="contacts">Контакты</h2>
<strong class="fw-bold d-block mb-1">Телефон</strong>
<a href="tel:+73432123456">+7 343 212-34-56</a>
<strong class="fw-bold d-block mt-3 mb-1">Веб-сайт</strong>
<a href="https://eco-line.group">eco-line.group</a>
</section>
"""


def main() -> int:
    checks: list[tuple[str, bool]] = []

    print("[нормализация номера]")
    cases = {
        "+7 982 605-20-19": "79826052019",
        "8 (982) 605-20-19": "79826052019",
        "89826052019": "79826052019",
        "9826052019": "79826052019",
        "7-982-605-20-19": "79826052019",
        # Восьмёрка это префикс выхода, а не код оператора: остальные цифры
        # остаются как есть.
        "8 (8442) 53-23-54": "78442532354",
        "12345": "",
        "": "",
    }
    for raw, want in cases.items():
        got = companium.normalize_phone(raw)
        checks.append((f"{raw!r} → {want!r}", got == want))

    print("\n[формат для карточки]")
    checks.append(("красивый формат", companium.pretty_phone("79826052019") == "+7 982 605-20-19"))
    checks.append(("мусор даёт пусто", companium.pretty_phone("123") == ""))

    print("\n[разбор карточки]")
    card = companium.parse(CARD, "6671213199")
    checks.append(("номер найден", card.phones == ["79826052019"]))
    checks.append(("почта найдена", card.emails == ["hs@eco-line.group"]))
    checks.append(("чужой номер из похожих не попал", "79120000000" not in card.phones))
    checks.append(("чужая почта не попала", "other@example.ru" not in card.emails))
    checks.append(("прочерк не стал сайтом", card.site == ""))
    checks.append(("есть контакты", card.has_contacts))
    checks.append(("первый номер по phone()", card.phone() == "79826052019"))

    print("\n[пустая карточка]")
    empty = companium.parse(EMPTY, "6678060174")
    checks.append(("номеров нет", empty.phones == []))
    checks.append(("контактов нет", not empty.has_contacts))
    checks.append(("причина названа", "не опубликованы" in empty.note))

    print("\n[сайт компании]")
    site = companium.parse(WITH_SITE, "6670011625")
    checks.append(("городской номер сохранён", site.phones == ["73432123456"]))
    checks.append(("сайт взят", site.site == "https://eco-line.group"))

    print("\n[секции контактов нет]")
    broken = companium.parse("<html><body>ничего</body></html>", "6670011625")
    checks.append(("пустая карточка не падает", broken.phones == []))
    checks.append(("причина названа", "нет секции контактов" in broken.note))

    print("\n[кэш]")
    sample = companium.Card(
        inn="9900000001",
        url="https://companium.ru/id/1-test",
        phones=["79826052019"],
        emails=["a@b.ru"],
    )
    companium.write_cache(sample)
    back = companium.read_cache("9900000001")
    checks.append(("карточка вернулась", back is not None))
    checks.append(("номер тот же", bool(back) and back.phones == ["79826052019"]))
    checks.append(("признак кэша", bool(back) and back.from_cache))
    # Просроченная запись не должна считаться свежей.
    checks.append(("просрочка отсекается", companium.read_cache("9900000001", ttl=0) is None))
    Path(companium._cache_path("9900000001")).unlink(missing_ok=True)

    print("\n[некорректный ИНН]")
    bad = companium.lookup("", use_cache=False)
    checks.append(("пустой ИНН не идёт в сеть", "не похож" in bad.note))
    short = companium.lookup("123", use_cache=False)
    checks.append(("короткий ИНН отклонён", "не похож" in short.note))

    failed = [name for name, ok in checks if not ok]
    for name, ok in checks:
        if not ok:
            print(f"  ПРОВАЛ: {name}")
    if failed:
        print(f"\nпровалено {len(failed)} из {len(checks)}")
        return 1
    print(f"\nвсе проверки пройдены ({len(checks)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
