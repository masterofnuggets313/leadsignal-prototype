#!/usr/bin/env python3
"""Сигнал найма с hh.ru: кто сейчас нанимает и насколько интенсивно.

    python hh_signals.py --query "product manager" --area 1 --pages 3
    python hh_signals.py --query "sdr" --area 113 --pages 2 --out out/signals_hh.csv
"""
from __future__ import annotations

import argparse
import csv
import logging
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

from leadgen.hh import (  # noqa: E402
    AREA_MOSCOW,
    AREA_RUSSIA,
    HhError,
    enrich_with_totals,
    hiring_signals,
)

AREAS = {"ru": AREA_RUSSIA, "msk": AREA_MOSCOW}


def main() -> int:
    parser = argparse.ArgumentParser(description="Сигнал найма с hh.ru")
    parser.add_argument("--query", required=True, help="поисковая фраза, например 'product manager'")
    parser.add_argument("--area", default="ru", choices=sorted(AREAS), help="регион")
    parser.add_argument("--pages", type=int, default=2, help="страниц выдачи (по 50 вакансий)")
    parser.add_argument(
        "--depth",
        type=int,
        default=20,
        help="у скольких компаний досчитать общее число открытых вакансий (0 — не считать)",
    )
    parser.add_argument("--out", default="out/signals_hh.csv")
    parser.add_argument("--top", type=int, default=15, help="сколько компаний показать")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(levelname)s %(message)s",
    )

    try:
        signals = hiring_signals(
            args.query, area=AREAS[args.area], pages=args.pages
        )
    except HhError as exc:
        print(f"hh: {exc}")
        return 2

    if not signals:
        print("hh: ничего не собрано")
        return 1

    if args.depth:
        signals = enrich_with_totals(signals, top_n=args.depth)

    out_path = BASE / args.out if not Path(args.out).is_absolute() else Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rows = [s.as_row() for s in signals]
    with out_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    total_vacancies = sum(s.vacancies for s in signals)
    print(
        f"запрос «{args.query}» · регион {args.area} · "
        f"компаний: {len(signals)} · вакансий: {total_vacancies}"
    )
    print()
    print(f"{'компания':<32} {'всего':>6} {'триггер':>8} {'доля':>6}  сигнал")
    print("-" * 74)
    for signal in signals[: args.top]:
        name = signal.company if len(signal.company) <= 30 else signal.company[:29] + "…"
        total = "—" if signal.total_open is None else str(signal.total_open)
        share = signal.trigger_share
        share_txt = "—" if share is None else f"{share * 100:.1f}%"
        print(
            f"{name:<32} {total:>6} {signal.vacancies:>8} {share_txt:>6}  {signal.strength}"
        )
    if len(signals) > args.top:
        print(f"... ещё {len(signals) - args.top}")

    counts: dict[str, int] = {}
    for signal in signals:
        counts[signal.strength] = counts.get(signal.strength, 0) + 1
    order = ["hot", "warm", "weak", "micro", "enterprise", "agency", "?"]
    print()
    print("по сигналу: " + " · ".join(f"{k} {counts[k]}" for k in order if k in counts))

    print()
    print(f"csv: {out_path}")
    print(f"собрано: {datetime.now().strftime('%d.%m.%Y %H:%M')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
