"""Проверки журнала действий пользователей: запись, изоляция по email."""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "webapp"))

import store  # noqa: E402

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
    store.DB_PATH = Path(tempfile.mkdtemp()) / "audit.sqlite3"
    store.init_db()

    store.log_action("a@example.ru", "run.start", "run", 1, "list: тест")
    store.log_action("b@example.ru", "export.csv", "run", 1, "query=клининг")
    store.log_action("a@example.ru", "export.xlsx", "run", 1, "x" * 700)

    a = store.list_audit("a@example.ru")
    eq(len(a), 2, "пользователь видит только свои действия")
    eq(a[0]["action"], "export.xlsx", "последнее действие сверху")
    eq(len(a[0]["detail"]), 500, "длинная деталь обрезана до 500 символов")
    truthy(all(row["email"] == "a@example.ru" for row in a), "чужие действия не попали")

    b = store.list_audit("b@example.ru")
    eq(len(b), 1, "второй пользователь видит только своё действие")
    eq(len(store.list_audit()), 3, "общая история доступна без фильтра (для отчёта)")

    print(f"\nвсе проверки пройдены ({checks})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
