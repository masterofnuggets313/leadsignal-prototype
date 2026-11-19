#!/usr/bin/env python3
"""Мост: сигнал найма с hh → вход существующего пайплайна.

Зачем: пайплайн умел находить людей на сайте компании, но ему неоткуда было
взять адрес сайта. hh отдаёт домен в профиле работодателя — этим и замыкается
цепочка «сигнал → домен → человек → канал».

    python hh_to_companies.py --query "руководитель отдела продаж" --area msk \
        --pages 3 --min-strength warm --limit 30

На выходе CSV с колонками name, site, inn, segment — ровно то, что читает
leadgen.pipeline.load_companies.
"""
from __future__ import annotations

import argparse
import csv
import logging
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

from leadgen.hh import (  # noqa: E402
    AREA_MOSCOW,
    AREA_RUSSIA,
    HhError,
    employer_profile,
    enrich_with_totals,
    hiring_signals,
)

AREAS = {"ru": AREA_RUSSIA, "msk": AREA_MOSCOW}
# От сильного к слабому: --min-strength берёт всё, что не слабее указанного.
STRENGTH_RANK = {
    "hot": 6,
    "warm": 5,
    "unverified": 5,
    "weak": 3,
    "micro": 2,
    "enterprise": 1,
    "agency": 0,
    "?": 0,
}


def main() -> int:
    parser = argparse.ArgumentParser(description="hh-сигнал → список компаний для пайплайна")
    parser.add_argument("--query", required=True)
    parser.add_argument("--area", default="msk", choices=sorted(AREAS))
    parser.add_argument("--pages", type=int, default=3)
    parser.add_argument(
        "--min-strength",
        default="warm",
        choices=["hot", "warm", "weak", "micro"],
        help="минимальная сила сигнала для отбора",
    )
    parser.add_argument("--limit", type=int, default=30, help="сколько компаний забрать")
    parser.add_argument("--depth", type=int, default=60, help="у скольких досчитать всего вакансий")
    parser.add_argument("--out", default="data/companies_from_hh.csv")
    parser.add_argument("--report", default="out/hh_leads.csv")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(levelname)s %(message)s",
    )

    try:
        signals = hiring_signals(args.query, area=AREAS[args.area], pages=args.pages)
    except HhError as exc:
        print(f"hh: {exc}")
        return 2

    if not signals:
        print("hh: ничего не собрано")
        return 1

    signals = enrich_with_totals(signals, top_n=args.depth)

    floor = STRENGTH_RANK[args.min_strength]
    picked = [s for s in signals if STRENGTH_RANK.get(s.strength, 0) >= floor]
    picked = picked[: args.limit]

    if not picked:
        print(f"hh: ни одна компания не дотянула до «{args.min_strength}»")
        return 1

    print(f"отобрано компаний: {len(picked)} (порог: {args.min_strength})")
    print()

    companies: list[dict] = []
    leads: list[dict] = []

    for index, signal in enumerate(picked, start=1):
        profile = employer_profile(signal.employer_id)
        if index < len(picked):
            time.sleep(1.5)

        if profile is None:
            print(f"  [{index:>2}] {signal.company[:34]:<36} профиль не разобран")
            continue

        domain = profile.domain
        mark = "" if domain else "  ← нет домена, пайплайн не пройдёт"
        print(
            f"  [{index:>2}] {signal.company[:34]:<36} "
            f"{signal.strength:<6} {signal.vacancies:>3} вакансий  {domain or '—'}{mark}"
        )

        if not domain:
            continue

        companies.append(
            {
                "name": profile.name or signal.company,
                "site": domain,
                "inn": "",
                "segment": (profile.industries[0] if profile.industries else ""),
            }
        )

        row = profile.as_row()
        row.update(
            {
                "strength": signal.strength,
                "trigger_vacancies": signal.vacancies,
                "total_open": signal.total_open,
                "trigger_share_pct": "" if signal.trigger_share is None
                else round(signal.trigger_share * 100, 1),
                "trigger_roles": "; ".join(signal.roles[:3]),
                "sample_vacancy_url": signal.sample_vacancy_url,
            }
        )
        leads.append(row)

    if not companies:
        print()
        print("ни одной компании с доменом — на вход пайплайну нечего дать")
        return 1

    out_path = BASE / args.out
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["name", "site", "inn", "segment"])
        writer.writeheader()
        writer.writerows(companies)

    report_path = BASE / args.report
    report_path.parent.mkdir(parents=True, exist_ok=True)
    with report_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(leads[0].keys()))
        writer.writeheader()
        writer.writerows(leads)

    print()
    print(f"компаний для пайплайна: {len(companies)} → {out_path}")
    print(f"расширенный отчёт:      {report_path}")
    print()
    print("дальше:")
    print(f"  python run.py --companies {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
