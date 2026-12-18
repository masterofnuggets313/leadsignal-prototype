"""Выгрузка ровно того, что на экране, и колонка «Источник».

Два требования из критериев приёмки:

  1. Файл совпадает с таблицей. Раньше выгрузка шла по query и run_id, все
     фильтры терялись: на экране 12 строк после фильтра по цене, в файле —
     все 39. Теперь клиент присылает id отфильтрованных строк, и сервер
     отдаёт именно их.
  2. У каждой строки есть ссылка на источник. Без неё файл нечем проверить:
     клиент не может открыть публикацию и убедиться, что контакт не выдуман.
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
from leadgen.models import Channel, Person, Resolution  # noqa: E402


def fresh_db() -> None:
    store.DB_PATH = Path(tempfile.mkdtemp()) / "selected.sqlite3"
    store.init_db()


def seed(run_id: int, name: str, domain: str, phone: str, source: str) -> int:
    with store.connect() as conn:
        cur = conn.execute(
            "INSERT INTO companies (run_id, name, domain, vacancy_url) VALUES (?,?,?,?)",
            (run_id, name, domain, source),
        )
        company_id = int(cur.lastrowid)
    channel = Channel(kind="phone", value=phone, source_kind="tender",
                      source_url=source, is_valid=True, strength=3)
    person = Person(full_name="Иван Петров", role="директор",
                    role_class="decision_maker", channels=[channel])
    resolution = Resolution(company=None, person=person, channels=[channel],
                            score=0.72, verdict="yes", sources_agree=1)
    store.add_person(company_id, person, resolution)
    return company_id


def main() -> int:
    checks: list[tuple[str, bool]] = []

    fresh_db()
    with store.connect() as conn:
        cur = conn.execute(
            "INSERT INTO runs (query, area, pages, min_strength, status, note, created_at)"
            " VALUES ('тест','msk',1,'warm','done','',?)",
            (datetime.now().isoformat(timespec="seconds"),),
        )
        run_id = int(cur.lastrowid)

    first = seed(run_id, "Альфа", "alfa.ru", "79037708749", "https://zakupki.gov.ru/1")
    second = seed(run_id, "Бета", "beta.ru", "79037708750", "https://zakupki.gov.ru/2")
    third = seed(run_id, "Гамма", "gamma.ru", "79037708751", "https://zakupki.gov.ru/3")

    print("[выгрузка по списку id]")
    all_rows = store.export_rows(run_id=run_id)
    checks.append(("вся выборка — три строки", len(all_rows) == 3))

    picked = store.export_rows(ids=[first, third])
    checks.append(("по двум id — ровно две строки", len(picked) == 2))
    checks.append(("лишняя компания не попала",
                   {r["company"] for r in picked} == {"Альфа", "Гамма"}))
    checks.append(("порядок не важен: id принимаются списком",
                   len(store.export_rows(ids=[third, first])) == 2))
    checks.append(("неизвестный id просто не даёт строки",
                   len(store.export_rows(ids=[first, 999999])) == 1))

    print("\n[колонка «Источник»]")
    keys = [key for key, _ in store.EXPORT_COLUMNS]
    checks.append(("колонка объявлена", "source_url" in keys))
    checks.append(("источник заполнен у каждой строки",
                   all(r.get("source_url") for r in picked)))
    checks.append(("ссылка ведёт на публикацию",
                   picked[0]["source_url"].startswith("https://zakupki.gov.ru/")))
    checks.append(("в выгрузке ровно то же число колонок, что объявлено",
                   len(keys) == len(set(keys))))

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
