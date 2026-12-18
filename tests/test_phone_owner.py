"""Чей номер: личный мобильный, рабочий отдел или компания.

Проверки появились после аудита живой базы: правило «любой телефон человека —
личный» было записано в четырёх местах (`tier.classify`, `models.Resolution`,
`store._best_phone`, `store.export_rows`) и во всех четырёх было неверным.
Из 649 телефонов ЛПР городскими оказались 610, и все они уходили клиенту с
подписью «личный», а лид получал метку «горячий». Продавец звонил по номеру
приёмной, думая, что это мобильный директора.

Правило теперь одно — `phones.owner`. Здесь фиксируется и оно само, и то,
что от него зависит: температура лида, подсказка в карточке, колонка в
выгрузке.
"""
from __future__ import annotations

import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "webapp"))

import store  # noqa: E402
from leadgen import phones, tier  # noqa: E402
from leadgen.models import Channel, Company, Person, Resolution  # noqa: E402

MOBILE = "79037708749"
LANDLINE = "78672303327"
TOLLFREE = "78005553535"


def person_channel(value: str, strength: int = 3, status: str = "probable") -> dict:
    return {
        "full_name": "Иван Петров",
        "role_class": "decision_maker",
        "channels": [
            {"kind": "phone", "value": value, "status": status,
             "guessed": False, "strength": strength}
        ],
    }


def fresh_db() -> None:
    store.DB_PATH = Path(tempfile.mkdtemp()) / "owner.sqlite3"
    store.init_db()


def seed(run_id: int, name: str, domain: str, person_phone: str) -> int:
    with store.connect() as conn:
        cur = conn.execute(
            "INSERT INTO companies (run_id, name, domain) VALUES (?,?,?)",
            (run_id, name, domain),
        )
        company_id = int(cur.lastrowid)
    channel = Channel(kind="phone", value=person_phone, source_kind="tender",
                      source_url="https://zakupki.gov.ru/x", is_valid=True,
                      strength=3, check_note="телефон из извещения")
    person = Person(full_name="Иван Петров", role="директор",
                    role_class="decision_maker", channels=[channel])
    resolution = Resolution(company=None, person=person, channels=[channel],
                            score=0.72, verdict="yes", sources_agree=1)
    store.add_person(company_id, person, resolution)
    return company_id


def main() -> int:
    checks: list[tuple[str, bool]] = []

    print("[правило: чей номер]")
    checks.append(("мобильный — личный",
                   phones.owner(MOBILE) == phones.OWNER_PERSONAL))
    checks.append(("городской рядом с ФИО — рабочий",
                   phones.owner(LANDLINE) == phones.OWNER_WORK))
    checks.append(("8-800 — рабочий, не личный",
                   phones.owner(TOLLFREE) == phones.OWNER_WORK))
    checks.append(("у компании личных не бывает",
                   phones.owner(MOBILE, "company") == phones.OWNER_COMPANY))
    checks.append(("городской у компании — номер компании",
                   phones.owner(LANDLINE, "company") == phones.OWNER_COMPANY))
    checks.append(("пусто значит пусто", phones.owner("") == ""))
    checks.append(("подписи без пустых мест",
                   all(v for k, v in phones.OWNER_LABELS.items() if k)))

    print("\n[формат номера: регресс двойного плюса]")
    checks.append(("плюс в строке не удваивается",
                   phones.pretty("+" + MOBILE) == "+7 903 770-87-49"))
    checks.append(("восьмёрка приводится к плюс семь",
                   phones.pretty("8" + MOBILE[1:]) == "+7 903 770-87-49"))
    checks.append(("пустая строка не превращается в плюс", phones.pretty("") == ""))

    print("\n[температура: городской номер не делает лид горячим]")
    landline = tier.classify([person_channel(LANDLINE)], [])
    checks.append(("городской не горячий", landline["tier"] != "hot"))
    checks.append(("городской подписан рабочим",
                   landline["phone_owner"] == phones.OWNER_WORK))
    checks.append(("подсказка зовёт в отдел",
                   "отдел" in landline["phone_hint"]))
    checks.append(("номер при этом готов к звонку", landline["phone_ready"] is True))

    mobile = tier.classify([person_channel(MOBILE)], [])
    checks.append(("мобильный делает горячим", mobile["tier"] == "hot"))
    checks.append(("мобильный подписан личным",
                   mobile["phone_owner"] == phones.OWNER_PERSONAL))
    checks.append(("личный приоритетнее рабочего",
                   mobile["priority"] > landline["priority"]))

    print("\n[температура: подтверждённая почта по-прежнему греет]")
    mixed = tier.classify(
        [{
            "full_name": "Иван Петров",
            "role_class": "decision_maker",
            "channels": [
                {"kind": "phone", "value": LANDLINE, "status": "probable",
                 "guessed": False, "strength": 3},
                {"kind": "email", "value": "i@acme.ru", "status": "verified",
                 "guessed": False, "strength": 3},
            ],
        }],
        [],
    )
    checks.append(("почта с подтверждением греет", mixed["tier"] == "hot"))
    checks.append(("но владелец телефона остался рабочим",
                   mixed["phone_owner"] == phones.OWNER_WORK))

    print("\n[модель: владелец в карточке]")
    landline_model = Resolution(
        company=Company("Acme"),
        person=Person(full_name="Иван Петров", channels=[
            Channel(kind="phone", value=LANDLINE, source_kind="tender", source_url="u", strength=3)
        ]),
        channels=[Channel(kind="phone", value=LANDLINE, source_kind="tender", source_url="u", strength=3)],
        score=0.8, verdict="yes",
    )
    checks.append(("в модели городской — рабочий",
                   landline_model.phone_owner == phones.OWNER_WORK))
    mobile_model = Resolution(
        company=Company("Acme"),
        person=Person(full_name="Иван Петров", channels=[
            Channel(kind="phone", value=MOBILE, source_kind="tender", source_url="u", strength=3)
        ]),
        channels=[Channel(kind="phone", value=MOBILE, source_kind="tender", source_url="u", strength=3)],
        score=0.8, verdict="yes",
    )
    checks.append(("в модели мобильный — личный",
                   mobile_model.phone_owner == phones.OWNER_PERSONAL))

    print("\n[выгрузка: колонка «Чей номер» не врёт]")
    fresh_db()
    with store.connect() as conn:
        cur = conn.execute(
            "INSERT INTO runs (query, area, pages, min_strength, status, note, created_at)"
            " VALUES ('тест','msk',1,'warm','done','',?)",
            (datetime.now().isoformat(timespec="seconds"),),
        )
        run_id = int(cur.lastrowid)
    seed(run_id, "Gamma", "gamma.ru", LANDLINE)
    seed(run_id, "Delta", "delta.ru", MOBILE)
    rows = {row["company"]: row for row in store.export_rows()}
    checks.append(("городской в выгрузке — рабочий",
                   rows["Gamma"]["phone_owner"] == phones.OWNER_WORK))
    checks.append(("мобильный в выгрузке — личный",
                   rows["Delta"]["phone_owner"] == phones.OWNER_PERSONAL))
    checks.append(("номер один, без склейки через точку с запятой",
                   ";" not in rows["Gamma"]["phone"]))
    checks.append(("городской не попал в счётчик личных",
                   sum(1 for r in rows.values()
                       if r["phone_owner"] == phones.OWNER_PERSONAL) == 1))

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
