#!/usr/bin/env python3
"""CLI прототипа.

    python run.py --input data/companies.csv --out out --limit 10
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

from leadgen.pipeline import Pipeline, load_companies, load_config, write_csv  # noqa: E402
from leadgen.report import write_report  # noqa: E402


def resolve_path(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else (BASE / path)


def main() -> int:
    parser = argparse.ArgumentParser(description="Прототип резолва ЛПР из открытых источников")
    parser.add_argument("--input", default="data/companies.csv")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--out", default="out")
    parser.add_argument("--limit", type=int, default=0, help="0 — обработать все")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(levelname)s %(message)s",
    )

    cfg = load_config(resolve_path(args.config))
    companies = load_companies(resolve_path(args.input))
    if args.limit:
        companies = companies[: args.limit]
    if not companies:
        print("нет компаний на входе")
        return 1

    print(f"компаний: {len(companies)} · сегмент: {cfg.get('segment')}")
    results = Pipeline(cfg).run(companies)

    out_dir = resolve_path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    write_csv(results, out_dir / "contacts.csv")
    write_report(
        results,
        out_dir / "report.html",
        meta={
            "segment": cfg.get("segment", ""),
            "timestamp": datetime.now().strftime("%d.%m.%Y %H:%M"),
            "sources": ", ".join(k for k, v in cfg["sources"].items() if v and v != "off"),
        },
    )

    total = len(results)
    with_person = sum(1 for r in results if r.person)
    accepted = sum(1 for r in results if r.verdict == "yes")
    with_channel = sum(
        1 for r in results if any(c.is_valid and not c.guessed for c in r.channels)
    )
    with_guess = sum(
        1 for r in results if any(c.is_valid and c.guessed for c in r.channels)
    )

    print(f"\nнайден человек:        {with_person}/{total}")
    print(f"score >= порога:       {accepted}/{total}")
    print(f"канал подтверждён:     {with_channel}/{total}")
    print(f"канал-гипотеза (MX):   {with_guess}/{total}")
    print(f"\nотчёт: {out_dir / 'report.html'}")
    print(f"csv:   {out_dir / 'contacts.csv'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
