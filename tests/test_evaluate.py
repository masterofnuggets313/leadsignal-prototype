"""Проверки замера: классы достоверности каналов.

Смысл ровно один, но он определяет все цифры в отчёте: адрес, собранный по
шаблону `фамилия@домен`, не становится найденным контактом от того, что домен
принимает почту. Если эту границу не держать, precision считается по 439
каналам вместо 6 — и выглядит прилично ровно до первой рассылки.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "webapp"))

import store  # noqa: E402
from leadgen.models import Channel, Evidence, Person, Resolution  # noqa: E402

sys.path.insert(0, str(ROOT / "eval"))
import evaluate  # noqa: E402


def fresh_db() -> None:
    store.DB_PATH = Path(tempfile.mkdtemp()) / "eval.sqlite3"
    store.init_db()


def seed_person(company_id: int, name: str, channels: list[Channel]) -> None:
    person = Person(full_name=name, role="директор", role_class="decision_maker",
                    channels=channels,
                    evidence=[Evidence("website", "https://acme.ru/team", "команда")])
    resolution = Resolution(company=None, person=person, channels=channels,
                            score=0.7, verdict="yes", sources_agree=2)
    store.add_person(company_id, person, resolution)


def main() -> int:
    checks: list[tuple[str, bool]] = []

    fresh_db()
    from datetime import datetime

    with store.connect() as conn:
        cur = conn.execute(
            "INSERT INTO runs (query, area, pages, min_strength, status, note, created_at)"
            " VALUES ('тест','msk',1,'warm','done','',?)",
            (datetime.now().isoformat(timespec="seconds"),),
        )
        run_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO companies (run_id, name, domain) VALUES (?,?,?)",
            (run_id, "Acme", "acme.ru"),
        )
        company_id = int(cur.lastrowid)

    seed_person(company_id, "Иван Петров", [
        # Гипотеза: домен принимает почту, но ящик не проверен.
        Channel(kind="email", value="i.petrov@acme.ru", source_kind="email_pattern",
                source_url="pattern:acme.ru", is_valid=True, guessed=True, strength=1),
        # Подтверждён: профиль открылся.
        Channel(kind="telegram", value="@petrov", source_kind="userbot",
                source_url="https://t.me/petrov", is_valid=True, guessed=False, strength=2),
        # Найден, но не подтверждён.
        Channel(kind="telegram", value="@maybe", source_kind="userbot",
                source_url="https://t.me/maybe", is_valid=False, guessed=False, strength=0),
    ])

    stats = evaluate.channel_breakdown()
    checks.append(("всего каналов три", stats["total"] == 3))
    checks.append(("гипотеза не считается контактом", stats["hypothesis"] == 1))
    checks.append(("подтверждённый посчитан", stats["confirmed"] == 1))
    checks.append(("непроверенный посчитан отдельно", stats["unconfirmed"] == 1))

    email = stats["by_kind"].get("email", {})
    checks.append(("почта попала только в гипотезы", email.get("hypothesis") == 1
                   and email.get("confirmed", 0) == 0))

    by_source = stats["by_source"].get("email_pattern", {})
    checks.append(("источник email_pattern не даёт подтверждённых",
                   by_source.get("confirmed", 0) == 0))

    # Пустая база не должна ронять замер.
    fresh_db()
    checks.append(("пустая база — нули, а не падение", evaluate.channel_breakdown()["total"] == 0))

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
