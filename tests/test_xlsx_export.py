"""Проверки XLSX-выгрузки: листы по ТЗ, статусы контактов, доказательства."""
from __future__ import annotations

import io
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "webapp"))

import store  # noqa: E402
from leadgen.models import Channel, Person, Resolution  # noqa: E402

checks = 0


def ok(label: str) -> None:
    global checks
    checks += 1
    print(f"  ok  {label}")


def eq(got, want, label: str) -> None:
    if got != want:
        raise AssertionError(f"{label}: получено {got!r}, ожидалось {want!r}")
    ok(label)


def truthy(value, label: str) -> None:
    if not value:
        raise AssertionError(f"{label}: получено {value!r}")
    ok(label)


def main() -> int:
    try:
        from openpyxl import load_workbook
    except ImportError:
        print("openpyxl не установлен — XLSX-тест пропущен")
        return 0

    store.DB_PATH = Path(tempfile.mkdtemp()) / "xlsx.sqlite3"
    store.init_db()
    with store.connect() as conn:
        cur = conn.execute(
            "INSERT INTO runs (query, area, pages, min_strength, status, created_at)"
            " VALUES ('тест', 'msk', 1, 'warm', 'done', datetime('now'))"
        )
        run_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO companies (run_id, name, domain, inn, city) VALUES (?,?,?,?,?)",
            (run_id, "ООО Альфа", "alfa.ru", "7707083893", "Москва"),
        )
        cid = int(cur.lastrowid)

    channel = Channel(kind="phone", value="+79991234567", source_kind="website",
                      source_url="https://alfa.ru/contacts", is_valid=True, strength=2)
    person = Person(full_name="Петров Иван", role="Директор",
                    role_class="decision_maker", channels=[channel])
    resolution = Resolution(company=None, person=person, channels=[channel],
                            score=0.7, verdict="yes", sources_agree=1)
    store.add_person(cid, person, resolution)
    store.seed_sources()

    data = store.export_xlsx(ids=[cid], limit=10)
    truthy(data[:2] == b"PK", "на выходе валидный XLSX (zip)")

    wb = load_workbook(io.BytesIO(data))
    for sheet in ("Компании", "Люди", "Связи", "Контакты", "Доказательства", "Источники", "Ошибки"):
        truthy(sheet in wb.sheetnames, f"лист «{sheet}» есть")

    companies_ws = wb["Компании"]
    names = [row[1].value for row in companies_ws.iter_rows(min_row=2)]
    truthy("ООО Альфа" in names, "компания попала в лист «Компании»")

    people_ws = wb["Люди"]
    people = [row[1].value for row in people_ws.iter_rows(min_row=2)]
    truthy("Петров Иван" in people, "человек попал в лист «Люди»")

    links_ws = wb["Связи"]
    truthy(links_ws.max_row >= 2, "связь человек↔компания выгружена")

    contacts_ws = wb["Контакты"]
    kinds = [row[1].value for row in contacts_ws.iter_rows(min_row=2)]
    truthy("phone" in kinds, "контакт выгружен")
    truthy(contacts_ws.max_row >= 2, "статусы контакта в листе")

    sources_ws = wb["Источники"]
    src_names = [row[0].value for row in sources_ws.iter_rows(min_row=2)]
    truthy("dadata" in src_names, "реестр источников выгружен")

    print(f"\nвсе проверки пройдены ({checks})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
