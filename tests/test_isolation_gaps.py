"""Проверки закрытия дыр изоляции из аудита 19.12: ключи импорта и сводка базы."""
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


def truthy(value, label: str) -> None:
    if not value:
        raise AssertionError(f"{label}: получено {value!r}")
    ok(label)


def main() -> int:
    store.DB_PATH = Path(tempfile.mkdtemp()) / "iso-gaps.sqlite3"
    store.init_db()
    with store.connect() as conn:
        a = conn.execute(
            "INSERT INTO runs (query, area, pages, min_strength, status, owner, created_at)"
            " VALUES ('', 'msk', 1, 'warm', 'done', 'a@x.ru', datetime('now'))"
        ).lastrowid
        b = conn.execute(
            "INSERT INTO runs (query, area, pages, min_strength, status, owner, created_at)"
            " VALUES ('', 'msk', 1, 'warm', 'done', 'b@x.ru', datetime('now'))"
        ).lastrowid
        for run_id, name, domain in ((a, "Альфа", "alfa.ru"), (b, "Бета", "beta.ru")):
            cid = conn.execute(
                "INSERT INTO companies (run_id, name, domain) VALUES (?,?,?)",
                (run_id, name, domain),
            ).lastrowid
            pid = conn.execute(
                "INSERT INTO people (company_id, full_name) VALUES (?,?)",
                (cid, f"Человек {name}"),
            ).lastrowid
            conn.execute(
                "INSERT INTO channels (person_id, kind, value, is_valid, strength)"
                " VALUES (?,?,?,1,3)", (pid, "phone", "+79990000001"),
            )

    keys_a = store.existing_company_keys("a@x.ru")
    truthy("domain:alfa.ru" in keys_a or "name:альфа" in keys_a, "ключи свого пользователя есть")
    truthy(not any("beta" in k for k in keys_a), "ключи чужого пользователя не попали")

    keys_b = store.existing_company_keys("b@x.ru")
    truthy(not any("alfa" in k for k in keys_b), "изоляция в обе стороны")

    stats_a = store.base_overview(ttl_days=14, owner="a@x.ru")
    stats_b = store.base_overview(ttl_days=14, owner="b@x.ru")
    truthy(stats_a["companies"] >= 1 and stats_b["companies"] >= 1, "сводка по владельцам считается")

    print(f"\nвсе проверки пройдены ({checks})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
