#!/usr/bin/env python3
"""Выгрузка базы ЛПР по запросу. Тот самый «дай базу», без браузера.

    python export.py                                  # вся база
    python export.py --query "недвижимость"           # по нише
    python export.py --query "стройка" --out out/x.csv --limit 1000

Почему отдельный CLI, а не только кнопка в интерфейсе. Выгрузку просят
скриптом: раз в день забрать базу, положить в CRM, отдать клиенту. Браузер
для этого не нужен, и веб-сервер поднимать тоже.

Формат — CSV с точкой с запятой и BOM: так Excel открывает кириллицу сразу,
без «импорта данных» и без кракозябр.
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "webapp"))

import store  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Выгрузка базы ЛПР")
    parser.add_argument("--query", default="", help="ниша или слово из названия")
    parser.add_argument("--limit", type=int, default=500)
    parser.add_argument("--out", default="out/base.csv")
    args = parser.parse_args()

    store.init_db()
    rows = store.export_rows(query=args.query, limit=args.limit)
    if not rows:
        print("в базе нет компаний под этот запрос")
        return 1

    path = Path(args.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, delimiter=";")
        writer.writerow([title for _, title in store.EXPORT_COLUMNS])
        for row in rows:
            writer.writerow([row.get(key, "") for key, _ in store.EXPORT_COLUMNS])

    with_person = sum(1 for r in rows if r["person"])
    print(f"строк:            {len(rows)}")
    print(f"с ФИО:            {with_person}")
    print(f"с телефоном:      {sum(1 for r in rows if r.get('phone'))}")
    print(f"с телеграмом:     {sum(1 for r in rows if r['telegram'])}")
    print(f"с почтой:         {sum(1 for r in rows if r['email'])}")
    print(f"с соцсетями:      {sum(1 for r in rows if r['socials'])}")
    print(f"только контакты компании: {sum(1 for r in rows if not r['person'])}")
    print()
    print("по потенциалу (первая колонка файла):")
    for label in ("Горячий", "Тёплый", "Холодный", "Нет данных"):
        count = sum(1 for r in rows if r.get("tier") == label)
        if count:
            print(f"  {label:12} {count}")
    print(f"\nфайл: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
