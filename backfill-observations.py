#!/usr/bin/env python3
"""Наполнить журнал наблюдений из того, что уже лежит в базе.

Журнал появился позже данных, поэтому у старых карточек истории нет. Но она
не потеряна: у каждого канала есть `found_at`, а у прогона — дата. Из этого
и собирается первая запись.

Даты берутся самые ранние из возможных: канал — по собственной дате находки,
человек — по дате первого прогона, где он встретился. При слиянии строк
одной компании `first_seen` берётся минимумом, `last_seen` максимумом,
поэтому повторный запуск скрипта ничего не портит.

    python backfill-observations.py
"""
from __future__ import annotations

import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "webapp"))

import store  # noqa: E402


def main() -> int:
    store.init_db()
    key = store._base_key("c")

    # Первая дата — когда канал или человек реально появился. Если у канала
    # своей даты нет, берём дату прогона: пустая дата выключает и историю,
    # и проверку срока жизни контакта.
    run_date = "coalesce(nullif({col}, ''), r.created_at)"

    statements = (
        (
            "люди",
            f"SELECT {key}, 'person', p.full_name,"
            f" {run_date.format(col='p.first_seen')},"
            f" {run_date.format(col='p.first_seen')}, r.id"
            " FROM companies c JOIN runs r ON c.run_id = r.id"
            " JOIN people p ON p.company_id = c.id"
            " WHERE coalesce(p.full_name,'') <> ''",
        ),
        (
            "каналы людей",
            f"SELECT {key}, 'person_channel', ch.kind || ':' || ch.value,"
            f" {run_date.format(col='ch.found_at')},"
            f" {run_date.format(col='ch.last_checked_at')}, r.id"
            " FROM companies c JOIN runs r ON c.run_id = r.id"
            " JOIN people p ON p.company_id = c.id"
            " JOIN channels ch ON ch.person_id = p.id"
            " WHERE coalesce(ch.value,'') <> '' AND ch.guessed = 0",
        ),
        (
            "каналы компаний",
            f"SELECT {key}, 'company_channel', cc.kind || ':' || cc.value,"
            f" {run_date.format(col='cc.found_at')},"
            f" {run_date.format(col='cc.last_checked_at')}, r.id"
            " FROM companies c JOIN runs r ON c.run_id = r.id"
            " JOIN company_channels cc ON cc.company_id = c.id"
            " WHERE coalesce(cc.value,'') <> ''",
        ),
    )

    total = 0
    with store.connect() as conn:
        for label, select in statements:
            cur = conn.execute(
                "INSERT INTO observations"
                " (company_key, kind, value, first_seen, last_seen, run_id)"
                " " + select +
                " ON CONFLICT(company_key, kind, value) DO UPDATE SET"
                "   first_seen = min(observations.first_seen, excluded.first_seen),"
                "   last_seen = max(observations.last_seen, excluded.last_seen)"
            )
            print(f"  {label}: {cur.rowcount}")
            total += max(cur.rowcount, 0)

        rows = conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
        keys = conn.execute(
            "SELECT COUNT(DISTINCT company_key) FROM observations"
        ).fetchone()[0]

    print()
    print(f"строк в журнале: {rows}, компаний с историей: {keys}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
