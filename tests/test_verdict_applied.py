"""Отметка «тот» доезжает до карточки сразу, а не в следующем прогоне.

Почему это отдельный набор. Петля подтверждения проверялась на чистом модуле
`leadgen.verdicts`: там канал поднимается в памяти. Но экран читает базу, и до
этой правки между нажатием и карточкой стоял целый прогон. Человек видел
«подтверждён» на кнопке и «вероятно» в строке канала, а статус ЛПР не менялся
вовсе. Такую цифру нельзя показывать: она выглядит как поломка.

Проверяется именно запись в базу: сила канала, примечание, статус человека,
исчезновение канала при «не тот» и точность по источникам.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "webapp"))

import store  # noqa: E402
from leadgen import verdicts  # noqa: E402
from leadgen.models import Channel, Person, Resolution  # noqa: E402


def ch(kind: str, value: str, strength: int = 1, source: str = "userbot",
       valid: bool = False, note: str = "") -> Channel:
    return Channel(kind=kind, value=value, source_kind=source,
                   source_url="https://example.test", is_valid=valid,
                   strength=strength, check_note=note)


def fresh_db() -> None:
    store.DB_PATH = Path(tempfile.mkdtemp()) / "verdict.sqlite3"
    store.init_db()
    with store.connect() as conn:
        conn.execute(
            "INSERT INTO runs (id, query, area, pages, min_strength, status, created_at)"
            " VALUES (1,'тест','msk',1,'weak','done','2026-11-21T10:00:00')"
        )


def seed(name: str, domain: str, channels: list[Channel],
         company_channels: list[Channel] | None = None) -> int:
    with store.connect() as conn:
        cur = conn.execute(
            "INSERT INTO companies (run_id, name, domain) VALUES (1,?,?)", (name, domain)
        )
        company_id = int(cur.lastrowid)
    person = Person(full_name="Иван Петров", role="директор",
                    role_class="decision_maker", channels=channels)
    resolution = Resolution(company=None, person=person, channels=channels,
                            score=0.55, verdict="unknown", sources_agree=1)
    store.add_person(company_id, person, resolution)
    for channel in company_channels or []:
        with store.connect() as conn:
            conn.execute(
                "INSERT INTO company_channels (company_id, kind, value, source_kind,"
                " source_url, is_valid, strength, check_note) VALUES (?,?,?,?,?,?,?,?)",
                (company_id, channel.kind, channel.value, channel.source_kind,
                 channel.source_url, 1 if channel.is_valid else 0, channel.strength,
                 channel.check_note),
            )
    return company_id


def channel_of(card: dict, kind: str, value: str) -> dict | None:
    for person in card.get("people") or []:
        for item in person.get("channels") or []:
            if item["kind"] == kind and item["value"].lstrip("@").lower() == value.lower():
                return item
    return None


def person_verdict(card: dict) -> str:
    people = card.get("people") or []
    return people[0]["verdict"] if people else ""


def main() -> int:
    checks: list[tuple[str, bool]] = []

    print("\n[«тот» на канале человека]")
    fresh_db()
    company_id = seed("Acme", "acme.ru", [
        ch("telegram", "@ivan_petrov", strength=1, source="userbot", note="совпало ФИО"),
    ])
    card = store.get_lead(company_id)
    checks.append(("до отметки канал не подтвержден",
                   channel_of(card, "telegram", "ivan_petrov")["is_valid"] == 0))
    checks.append(("до отметки ЛПР не подтвержден", person_verdict(card) == "unknown"))

    store.save_verdict("telegram", "@ivan_petrov", "yes", person_name="Иван Петров",
                       company="Acme")
    removed, promoted = store.apply_verdicts_to_company(company_id, store.get_verdicts())
    checks.append(("ничего не удалено", removed == 0))
    checks.append(("канал поднят", promoted == 1))

    card = store.get_lead(company_id)
    item = channel_of(card, "telegram", "ivan_petrov")
    checks.append(("сила канала 2", item["strength"] == 2))
    checks.append(("канал валиден", item["is_valid"] == 1))
    checks.append(("статус подтвержден", item["status"] == "verified"))
    checks.append(("примечание объясняет почему", "подтверждено вручную" in item["check_note"]))
    checks.append(("старое примечание сохранено", "совпало ФИО" in item["check_note"]))
    checks.append(("человек стал ЛПР", person_verdict(card) == "yes"))

    print("\n[повторное нажатие не дублирует примечание]")
    store.apply_verdicts_to_company(company_id, store.get_verdicts())
    card = store.get_lead(company_id)
    item = channel_of(card, "telegram", "ivan_petrov")
    checks.append(("отметка одна", item["check_note"].count("подтверждено вручную") == 1))
    checks.append(("сила не выросла выше 2", item["strength"] == 2))

    print("\n[«не тот» убирает канал из карточки]")
    store.save_verdict("email", "ivan@acme.ru", "no", company="Acme")
    with store.connect() as conn:
        person_id = conn.execute(
            "SELECT id FROM people WHERE company_id = ?", (company_id,)
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO channels (person_id, kind, value, source_kind, source_url,"
            " is_valid, guessed, strength, check_note) VALUES (?,?,?,?,?,?,?,?,?)",
            (person_id, "email", "ivan@acme.ru", "email_pattern", "https://acme.ru", 0, 0, 1, ""),
        )
    card = store.get_lead(company_id)
    checks.append(("канал был", channel_of(card, "email", "ivan@acme.ru") is not None))
    removed, _ = store.apply_verdicts_to_company(company_id, store.get_verdicts())
    checks.append(("канал удален", removed == 1))
    card = store.get_lead(company_id)
    checks.append(("в карточке его нет", channel_of(card, "email", "ivan@acme.ru") is None))

    print("\n[«тот» на общем контакте компании]")
    fresh_db()
    company_id = seed("Beta", "beta.ru", [], [
        ch("phone", "74950000000", strength=1, source="website", valid=False,
           note="номер на сайте"),
    ])
    store.save_verdict("phone", "74950000000", "yes", company="Beta")
    store.apply_verdicts_to_company(company_id, store.get_verdicts())
    card = store.get_lead(company_id)
    company_phone = [c for c in card["company_channels"] if c["kind"] == "phone"][0]
    checks.append(("номер компании подтвержден", company_phone["strength"] == 2))
    checks.append(("примечание у номера компании",
                   "подтверждено вручную" in company_phone["check_note"]))
    checks.append(("человек не назначен ЛПР по общему номеру",
                   person_verdict(card) == "unknown"))

    print("\n[точность по источникам считает знаменатель]")
    fresh_db()
    company_id = seed("Gamma", "gamma.ru", [
        ch("telegram", "@real", strength=1, source="userbot"),
        ch("telegram", "@twin", strength=1, source="userbot"),
        ch("email", "a@gamma.ru", strength=1, source="email_pattern"),
    ])
    store.save_verdict("telegram", "@real", "yes", company="Gamma")
    store.save_verdict("telegram", "@twin", "no", company="Gamma")
    store.save_verdict("email", "a@gamma.ru", "no", company="Gamma")
    rows = {row["source"]: row for row in store.precision_by_source()}
    checks.append(("юзербот посчитан", rows.get("userbot", {}).get("total") == 2))
    checks.append(("у юзербота 1 попадание", rows.get("userbot", {}).get("yes") == 1))
    checks.append(("у юзербота 1 промах", rows.get("userbot", {}).get("no") == 1))
    checks.append(("precision юзербота 0,5", rows.get("userbot", {}).get("precision") == 0.5))
    checks.append(("шаблон адреса в промахе", rows.get("email_pattern", {}).get("no") == 1))
    checks.append(("у шаблона total 1", rows.get("email_pattern", {}).get("total") == 1))

    print("\n[решение по несуществующей карточке не падает]")
    try:
        store.apply_verdicts_to_company(99999, store.get_verdicts())
        ok = True
    except Exception:
        ok = False
    checks.append(("нет исключения", ok))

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
