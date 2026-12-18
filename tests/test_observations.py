"""Журнал наблюдений: когда появился контакт и не плодит ли он строки.

Смысл проверок — не «работает ли INSERT», а два обещания из ТЗ:

  1. По карточке видно, когда впервые появился человек и каждый канал.
  2. Повторный прогон не создаёт дублей, а сдвигает дату последней встречи.

Второе важнее первого: если журнал растёт от каждого прогона, он превращается
в лог на миллион строк, и вопрос «когда сменился закупщик» снова остаётся без
ответа — только теперь из-за объёма.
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
from leadgen.models import Channel, Company, Person, Resolution  # noqa: E402

INN = "7707083893"


def fresh_db() -> None:
    store.DB_PATH = Path(tempfile.mkdtemp()) / "obs.sqlite3"
    store.init_db()


def new_run() -> int:
    with store.connect() as conn:
        cur = conn.execute(
            "INSERT INTO runs (query, area, pages, min_strength, status, note, created_at)"
            " VALUES ('тест','msk',1,'warm','done','',?)",
            (datetime.now().isoformat(timespec="seconds"),),
        )
        return int(cur.lastrowid)


def add_card(run_id: int, name: str, phone: str, person: str) -> int:
    with store.connect() as conn:
        cur = conn.execute(
            "INSERT INTO companies (run_id, name, inn) VALUES (?,?,?)",
            (run_id, name, INN),
        )
        company_id = int(cur.lastrowid)
    channel = Channel(kind="phone", value=phone, source_kind="tender",
                      source_url="u", is_valid=True, strength=3)
    person_obj = Person(full_name=person, role="директор",
                        role_class="decision_maker", channels=[channel])
    resolution = Resolution(company=None, person=person_obj, channels=[channel],
                            score=0.8, verdict="yes", sources_agree=1)
    store.add_person(company_id, person_obj, resolution)
    store.note_observations(company_id)
    return company_id


def rows_for(company_id: int) -> list[dict]:
    return store.company_observations(company_id)


def main() -> int:
    checks: list[tuple[str, bool]] = []

    print("[первая встреча попадает в журнал]")
    fresh_db()
    run1 = new_run()
    first_id = add_card(run1, "Ромашка", "79037708749", "Иван Петров")
    first = rows_for(first_id)
    kinds = {row["kind"] for row in first}
    checks.append(("человек записан", "person" in kinds))
    checks.append(("канал человека записан", "person_channel" in kinds))
    checks.append(("дата первой встречи есть",
                   all(row["first_seen"] for row in first)))
    checks.append(("первая и последняя совпадают",
                   all(row["first_seen"] == row["last_seen"] for row in first)))

    print("\n[повторный прогон не плодит строки]")
    run2 = new_run()
    second_id = add_card(run2, "Ромашка", "79037708749", "Иван Петров")
    second = rows_for(second_id)
    checks.append(("строк столько же", len(second) == len(first)))
    checks.append(("дата первой встречи не сдвинулась",
                   {r["value"]: r["first_seen"] for r in second}
                   == {r["value"]: r["first_seen"] for r in first}))
    with store.connect() as conn:
        total = conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
    checks.append(("в таблице нет дублей", total == len(first)))

    print("\n[смена человека видна]")
    run3 = new_run()
    third_id = add_card(run3, "Ромашка", "79037708749", "Пётр Сидоров")
    third = rows_for(third_id)
    people = [r["value"] for r in third if r["kind"] == "person"]
    checks.append(("оба человека в истории", sorted(people) == ["Иван Петров", "Пётр Сидоров"]))
    checks.append(("старый контакт не исчез",
                   any(r["value"].endswith("79037708749") for r in third)))

    print("\n[ключ компании: ИНН важнее названия]")
    run4 = new_run()
    renamed_id = add_card(run4, "Ромашка-Переименованная", "79037708749", "Пётр Сидоров")
    renamed = rows_for(renamed_id)
    checks.append(("переименование не разорвало историю",
                   len(renamed) == len(third)))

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
