"""Проверки изоляции данных по пользователям: прогоны, база, импорты."""
from __future__ import annotations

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
    store.DB_PATH = Path(tempfile.mkdtemp()) / "iso.sqlite3"
    store.init_db()

    run_a = store.create_run("", "msk", 1, "warm", owner="a@example.ru")
    run_b = store.create_run("", "msk", 1, "warm", owner="b@example.ru")
    run_legacy = store.create_run("", "msk", 1, "warm")  # owner = '' (наследие)

    # Компании в каждом прогоне
    ids = {}
    with store.connect() as conn:
        for run_id, name, domain in ((run_a, "ООО Альфа", "alfa.ru"),
                                     (run_b, "ООО Бета", "beta.ru"),
                                     (run_legacy, "ООО Легаси", "legacy.ru")):
            cur = conn.execute(
                "INSERT INTO companies (run_id, name, domain) VALUES (?,?,?)",
                (run_id, name, domain),
            )
            ids[name] = int(cur.lastrowid)
            conn.execute("UPDATE runs SET status = 'done' WHERE id = ?", (run_id,))

    # 1. Список прогонов: свои + наследие, чужих нет.
    names_a = {r["id"] for r in store.list_runs("a@example.ru")}
    truthy(run_a in names_a, "свой прогон виден")
    truthy(run_legacy in names_a, "прогон без владельца (наследие) виден")
    truthy(run_b not in names_a, "чужой прогон не виден")

    # 2. Видимость конкретного прогона.
    eq(store.run_visible(run_b, "a@example.ru"), False, "чужой прогон недоступен")
    eq(store.run_visible(run_b, "b@example.ru"), True, "свой прогон доступен")
    eq(store.run_visible(run_legacy, "a@example.ru"), True, "наследие доступно всем")

    # 3. Последний прогон — только среди доступных.
    latest_b = store.latest_run_id("b@example.ru")
    truthy(latest_b in (run_b, run_legacy) and latest_b != run_a,
           "последний прогон для b — свой или наследие, но не чужой")

    # 4. База: компании чужих прогонов не попадают.
    with store.connect() as conn:
        conn.execute(
            "INSERT INTO company_channels (company_id, kind, value, source_kind, is_valid)"
            " VALUES (?,?,?,?,1)", (ids["ООО Альфа"], "phone", "+79990000001", "website"),
        )
        conn.execute(
            "INSERT INTO company_channels (company_id, kind, value, source_kind, is_valid)"
            " VALUES (?,?,?,?,1)", (ids["ООО Бета"], "phone", "+79990000002", "website"),
        )
        conn.execute(
            "INSERT INTO company_channels (company_id, kind, value, source_kind, is_valid)"
            " VALUES (?,?,?,?,1)", (ids["ООО Легаси"], "phone", "+79990000003", "website"),
        )

    base_a = {c["name"] for c in store.list_base_companies(limit=50, owner="a@example.ru")}
    truthy("ООО Альфа" in base_a, "своя компания в базе видна")
    truthy("ООО Бета" not in base_a, "чужая компания в базе не видна")
    truthy("ООО Легаси" in base_a, "наследие в базе видно")

    rows_a = store.export_rows(limit=50, owner="a@example.ru")
    names_in_export = {r["company"] for r in rows_a}
    truthy("ООО Бета" not in names_in_export, "чужая компания не попадает в выгрузку")

    # 5. Импорты: свои + наследие.
    imp_a = store.add_import("a.csv", "f1.csv", {}, 1, 1, 0, 0, "", owner="a@example.ru")
    imp_b = store.add_import("b.csv", "f2.csv", {}, 1, 1, 0, 0, "", owner="b@example.ru")
    seen_a = {i["id"] for i in store.list_imports(20, "a@example.ru")}
    truthy(imp_a in seen_a and imp_b not in seen_a, "чужие импорты не видны")

    print(f"\nвсе проверки пройдены ({checks})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
