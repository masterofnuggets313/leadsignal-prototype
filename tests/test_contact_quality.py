"""Качество контакта: один адрес вместо шести и никаких заглушек.

Смысл проверок. Пока на человека приходилось шесть адресов, выгрузка выглядела
богатой, а на деле клиент получал шесть догадок и отправлял письмо в шесть
ящиков. Это не контакт, а спам, и первый же клиент это замечает.

Второй дефект того же рода: номер 7 999 000-00-00 проходил как мобильный,
потому что проверка правдоподобности стояла только в функции для городских
номеров. Такой номер выглядит настоящим и уводит звонок в пустоту.

Проверяется:
  1. заглушки отбрасываются и в мобильной ветке, и в общей;
  2. шаблон домена учится по опубликованным адресам, а не придумывается;
  3. на человека выдается один адрес, а не шесть;
  4. уверенность и происхождение шаблона видны в примечании;
  5. проверка MX не стирает примечание о шаблоне.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from leadgen import phones  # noqa: E402
from leadgen.models import Person  # noqa: E402
from leadgen.normalize import (  # noqa: E402
    email_candidate,
    email_patterns,
    infer_email_pattern,
    match_email_template,
    split_fio,
)
from leadgen.sources import email_candidates  # noqa: E402
from leadgen.verify import verify_person_channels  # noqa: E402


def main() -> int:
    checks: list[tuple[str, bool]] = []

    # 1. Заглушки.
    checks.append(("заглушка 7 999 000-00-00 не мобильный",
                   phones.normalize("79990000000") == ""))
    checks.append(("заглушка не проходит и как любой номер",
                   phones.normalize_any("79990000000") == ""))
    checks.append(("настоящий мобильный сохраняется",
                   phones.normalize("79261234567") == "79261234567"))
    checks.append(("настоящий городской сохраняется",
                   phones.normalize_any("+7 495 981-01-85") == "74959810185"))
    checks.append(("заглушка из tel-ссылки не извлекается",
                   "79990000000" not in phones.extract("", ["tel:+79990000000"])))

    # 2. Шаблон учится по фактам.
    observed = [
        "ivan.petrov@acme.ru",
        "anna.smirnova@acme.ru",
        "info@acme.ru",
    ]
    names = ["Петров Иван", "Смирнова Анна"]
    pattern = infer_email_pattern("acme.ru", observed, names)
    checks.append(("шаблон выведен", pattern["known"] is True))
    checks.append(("шаблон это имя и фамилия через точку",
                   pattern["template"] == "first.last"))
    checks.append(("совпадений два", pattern["votes"] == 2))
    checks.append(("уверенность растет с числом совпадений",
                   pattern["confidence"] >= 0.8))
    checks.append(("общий адрес не считается совпадением",
                   match_email_template("info", "Петров Иван") == ""))

    empty = infer_email_pattern("acme.ru", ["info@acme.ru", "sales@acme.ru"], names)
    checks.append(("без совпадений шаблон не выведен", empty["known"] is False))
    checks.append(("невыведенный шаблон честно неуверенный",
                   empty["confidence"] <= 0.3))

    # 3. Один адрес на человека.
    candidate = email_candidate("Петров Иван", "acme.ru", pattern)
    checks.append(("адрес собран по выученному шаблону",
                   candidate == "ivan.petrov@acme.ru"))

    person = Person(full_name="Петров Иван", role="Коммерческий директор")
    channels = email_candidates(person, "acme.ru", pattern)
    person.channels = list(channels)
    checks.append(("на человека один адрес", len(channels) == 1))
    checks.append(("адрес помечен как догадка", channels[0].guessed is True))
    checks.append(("шаблон назван в примечании",
                   "first.last" in channels[0].check_note))
    checks.append(("уверенность видна в примечании",
                   "уверенность" in channels[0].check_note))

    unknown = email_candidates(person, "other.ru", empty)
    checks.append(("при неизвестном шаблоне адрес все равно один",
                   len(unknown) == 1))
    checks.append(("неизвестный шаблон назван прямо",
                   "не выведен" in unknown[0].check_note))

    # 3.1. Имя и отчество без фамилии: адрес собрать нельзя.
    no_surname = Person(full_name="Олег Александрович", role="Директор")
    checks.append(("без фамилии адрес не выдумывается",
                   email_candidates(no_surname, "kelnik.ru", pattern) == []))
    checks.append(("имя и отчество не путаются с фамилией",
                   split_fio("Олег Александрович")[1] == ""))

    # 3.2. Женские фамилии не переворачиваются.
    checks.append(("фамилия сначала распознана",
                   split_fio("Петрова Нина")[:2] == ("Нина", "Петрова")))
    checks.append(("имя сначала распознано",
                   split_fio("Нина Петрова")[:2] == ("Нина", "Петрова")))

    # 4. Проверка MX не стирает происхождение шаблона.
    verify_person_channels(person, want_smtp=False)
    note = person.channels[0].check_note
    checks.append(("после проверки шаблон остался в примечании",
                   "first.last" in note))
    checks.append(("после проверки осталась уверенность",
                   "уверенность" in note))

    # 5. Старый генератор не удален: он нужен для сравнения и для тестов.
    legacy = email_patterns("Петров Иван", "acme.ru")
    checks.append(("старый генератор по-прежнему отдает варианты",
                   len(legacy) >= 6 and legacy[0] == "ivan.petrov@acme.ru"))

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
