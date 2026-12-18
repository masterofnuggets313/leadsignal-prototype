#!/usr/bin/env python3
"""Перенести повод из файла извещений в карточки компаний.

Зачем. Ниша, цена и срок подачи раньше жили только в `data/tenders.json` и
подклеивались к строке на чтении по номеру из URL. Из-за этого фильтры по
цене и сроку были невозможны: в базе нечего отбирать. ТЗ требует нишу и город
отдельными полями, поэтому повод переносится в `companies` один раз, а новые
прогоны пишут его сразу при сохранении.

Номер извещения берётся из ссылки на закупку: отдельного поля в базе нет,
а выдумывать колонку ради одного источника дороже, чем разобрать URL.

    python backfill-triggers.py
    python backfill-triggers.py --dry-run
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "webapp"))

import store  # noqa: E402
from leadgen import tenders  # noqa: E402

_REG = re.compile(r"regNumber=(\d+)")


def reg_of(url: str) -> str:
    match = _REG.search(url or "")
    return match.group(1) if match else ""


def main() -> int:
    parser = argparse.ArgumentParser(description="Повод из извещений в карточки")
    parser.add_argument("--dry-run", action="store_true", help="только показать")
    args = parser.parse_args()

    store.init_db()

    target = BASE / "data" / "tenders.json"
    if not target.exists():
        print(f"нет файла извещений: {target}")
        return 1

    index: dict[str, dict] = {}
    for notice in tenders.load(target):
        index[str(notice.reg_number)] = {
            "niche": notice.niche or "",
            "price": notice.price,
            "deadline": notice.deadline or "",
        }
    print(f"извещений в файле: {len(index)}")

    with store.connect() as conn:
        rows = conn.execute(
            "SELECT id, name, vacancy_url, niche, price, deadline FROM companies"
            " WHERE coalesce(vacancy_url,'') <> ''"
        ).fetchall()

    filled = 0
    skipped = 0
    unknown = 0
    for row in rows:
        number = reg_of(row["vacancy_url"])
        data = index.get(number)
        if not data:
            unknown += 1
            continue
        if row["niche"] and row["deadline"] and row["price"]:
            skipped += 1
            continue
        if args.dry_run:
            print(
                f"  {row['name'][:34]:34s} → {data['niche'] or '—'}, "
                f"{data['price'] or '—'}, {data['deadline'] or '—'}"
            )
        else:
            with store.connect() as conn:
                conn.execute(
                    "UPDATE companies SET"
                    "  niche = coalesce(nullif(?, ''), niche),"
                    "  price = coalesce(?, price),"
                    "  deadline = coalesce(nullif(?, ''), deadline)"
                    " WHERE id = ?",
                    (data["niche"], data["price"], data["deadline"], row["id"]),
                )
        filled += 1

    print()
    print(f"карточек со ссылкой: {len(rows)}, обновлено: {filled}, "
          f"уже было: {skipped}, номера нет в файле: {unknown}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
