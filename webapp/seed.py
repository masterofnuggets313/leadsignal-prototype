#!/usr/bin/env python3
"""Наполняет базу одним настоящим прогоном, чтобы интерфейс открывался не пустым.

    python webapp/seed.py
    python webapp/seed.py --query "директор по маркетингу" --limit 6

Делает ровно то же, что кнопка «Собрать», только в терминале и с прогрессом.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import store  # noqa: E402
import runner  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Первичное наполнение базы")
    parser.add_argument("--query", default="руководитель отдела продаж")
    parser.add_argument("--area", default="msk", choices=["msk", "ru"])
    parser.add_argument("--pages", type=int, default=3)
    parser.add_argument("--min-strength", default="warm", choices=["hot", "warm", "weak"])
    parser.add_argument("--limit", type=int, default=8)
    parser.add_argument("--depth", type=int, default=40)
    args = parser.parse_args()

    store.init_db()
    run_id = store.create_run(args.query, args.area, args.pages, args.min_strength)
    print(f"прогон #{run_id}: «{args.query}» · {args.area} · {args.pages} стр.")

    runner.collect(
        run_id=run_id,
        query=args.query,
        area=args.area,
        pages=args.pages,
        min_strength=args.min_strength,
        limit=args.limit,
        depth=args.depth,
    )

    run = store.get_run(run_id)
    stats = store.stats(run_id)
    print()
    print(f"статус:   {run['status']}  {run['note'][:120]}")
    print(f"компаний: {stats['companies']} (с доменом {stats['with_domain']})")
    print(f"людей:    {stats['people']}")
    print(f"каналов:  подтверждено {stats['channels_confirmed']} · гипотез {stats['channels_guessed']}")
    print()
    print("теперь: python webapp/app.py  →  http://127.0.0.1:8000")
    return 0 if run["status"] == "done" else 1


if __name__ == "__main__":
    raise SystemExit(main())
