"""Статус контакта и срок жизни.

Главное, что здесь фиксируется: «подтверждён» — это не «домен принимает
почту» и не «нашёлся человек с такой фамилией». Раньше в отчёте стояло
`is_valid=1 → подтверждён`, и шесть каналов числились подтверждёнными,
хотя проверка вернула только совпадение ФИО. Клиент, который звонит по
такому контакту, попадает не туда — и это хуже, чем пустая карточка.
"""
from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from leadgen import contact_status as cs  # noqa: E402
from leadgen.models import Channel  # noqa: E402


def ch(**kwargs) -> Channel:
    base = dict(kind="telegram", value="@x", source_kind="website",
                source_url="https://example.ru", strength=0, guessed=False,
                check_note="")
    base.update(kwargs)
    return Channel(**base)


def days_ago(n: int) -> str:
    return (date.today() - timedelta(days=n)).isoformat()


def main() -> int:
    checks: list[tuple[str, bool]] = []

    print("\n[проверка «да» — это strength 2]")
    checks.append(("профиль подтверждён", cs.status(ch(strength=2)) == "verified"))
    checks.append(("совпало только имя — вероятно", cs.status(ch(strength=1)) == "probable"))
    checks.append(("не проверялся — не проверен", cs.status(ch(strength=0)) == "unverified"))

    print("\n[гипотеза по шаблону никогда не подтверждена]")
    guess = ch(kind="email", value="i.petrov@acme.ru", source_kind="email_pattern",
               guessed=True, strength=1, check_note="паттерн; MX есть")
    checks.append(("MX — не подтверждение", cs.status(guess) == "probable"))
    checks.append(("в пояснении сказано про шаблон",
                   "шаблон" in cs.explain(guess)))
    strong_guess = ch(kind="email", value="a@acme.ru", source_kind="email_pattern",
                      guessed=True, strength=2)
    checks.append(("даже strength 2 не поднимает гипотезу", cs.status(strong_guess) == "probable"))

    print("\n[телефон: позвонить нельзя — значит не подтверждён]")
    person_phone = ch(kind="phone", value="79037708749", strength=2,
                      check_note="номер указан в блоке сотрудника")
    checks.append(("номер рядом с ФИО — вероятно, не подтверждён",
                   cs.status(person_phone, "person") == "probable"))
    company_phone = ch(kind="phone", value="74951234567", strength=2,
                       check_note="номер опубликован компанией")
    checks.append(("номер компании на странице контактов — подтверждён",
                   cs.status(company_phone, "company") == "verified"))
    weak_company = ch(kind="phone", value="74951234567", strength=1)
    checks.append(("номер компании без контекста — вероятно",
                   cs.status(weak_company, "company") == "probable"))
    checks.append(("в пояснении сказано про принадлежность",
                   "принадлежность" in cs.explain(person_phone, "person")))

    print("\n[отказ отличается от «не смог проверить»]")
    dead = ch(strength=0, check_note="проверено userbot: такого аккаунта нет")
    checks.append(("явный отказ — отклонён", cs.status(dead) == "rejected"))
    net = ch(strength=0, check_note="не проверено: t.me недоступен, в каталоге нет")
    checks.append(("сетевая ошибка — не отклонён", cs.status(net) == "unverified"))
    checks.append(("отказ объяснён словами проверки",
                   "аккаунта нет" in cs.explain(dead)))

    print("\n[срок жизни зависит от источника, а не один на всех]")
    fresh_site = ch(strength=2, found_at=days_ago(10))
    checks.append(("свежий сайт подтверждён", cs.status(fresh_site) == "verified"))
    old_site = ch(strength=2, found_at=days_ago(400))
    checks.append(("сайт старше года — уже вероятно", cs.status(old_site) == "probable"))
    checks.append(("и это сказано в причине", "срок истёк" in cs.explain(old_site)))
    old_guess = ch(kind="email", guessed=True, strength=1, found_at=days_ago(45))
    checks.append(("шаблон живёт 30 дней, а не 365",
                   cs.ttl_days(old_guess) == 30))
    checks.append(("шаблон старше 30 дней просрочен", cs.is_stale(old_guess)))
    checks.append(("сайт за 45 дней не просрочен", not cs.is_stale(fresh_site)))
    checks.append(("у website срок больше, чем у гипотезы",
                   cs.ttl_days(fresh_site) > cs.ttl_days(old_guess)))

    print("\n[дата проверки важнее даты находки]")
    checked = ch(strength=2, found_at=days_ago(500), last_checked_at=days_ago(3))
    checks.append(("считаем по последней проверке", cs.age_days(checked) == 3))
    checks.append(("и контакт свежий", cs.status(checked) == "verified"))
    no_dates = ch(strength=2)
    checks.append(("без дат возраст не выдумывается", cs.age_days(no_dates) is None))
    checks.append(("без дат не считается просроченным", not cs.is_stale(no_dates)))

    print("\n[сводка по каналам]")
    summary = cs.summarize([ch(strength=2), ch(strength=1), ch(strength=0),
                            ch(strength=0, check_note="профиля нет")])
    checks.append(("подтверждён один", summary["verified"] == 1))
    checks.append(("вероятно один", summary["probable"] == 1))
    checks.append(("не проверен один", summary["unverified"] == 1))
    checks.append(("отклонён один", summary["rejected"] == 1))
    checks.append(("сумма сходится", sum(summary.values()) == 4))

    print("\n[срок в виде даты — для колонки «действителен до»]")
    checks.append(("дата истечения считается",
                   cs.stale_after(ch(strength=2, found_at="2026-01-01")) == "2027-01-01"))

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
