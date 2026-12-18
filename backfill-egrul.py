#!/usr/bin/env python3
"""Дозаполнить карточки компаний из ЕГРЮЛ через DaData.

Зачем отдельным скриптом, а не шагом конвейера. Данные ЕГРЮЛ меняются
медленно: ОКВЭД, руководитель и адрес у действующей компании живут годами.
Дёргать их на каждом прогоне — это 900 запросов ради того, что уже лежит в
базе. Поэтому наполнение идёт разово и повторяется только для карточек,
у которых `egrul_at` пустой или старше `--ttl-days`.

Что даёт бесплатный тариф DaData (проверено на живом ИНН):
    ОКВЭД, статус, город, адрес, юрлицо, руководитель и должность, филиалы.
Чего не даёт: численность сотрудников и личные контакты — это платные
тарифы. Поэтому `size` остаётся пустым, и это честно видно в карточке.

    python backfill-egrul.py --limit 50
    python backfill-egrul.py --dry-run --limit 5
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "webapp"))

import store  # noqa: E402
from leadgen import dadata  # noqa: E402
from leadgen.regions import city_of, resolve_region  # noqa: E402

log = logging.getLogger("backfill-egrul")


def stale_cutoff(ttl_days: int) -> str:
    if ttl_days <= 0:
        return ""
    return (datetime.now() - timedelta(days=ttl_days)).isoformat(timespec="seconds")


def pick(limit: int, ttl_days: int) -> list[dict]:
    """Карточки с ИНН, которые ещё не наполняли или пора обновить."""
    cutoff = stale_cutoff(ttl_days)
    with store.connect() as conn:
        rows = conn.execute(
            "SELECT id, name, inn, okved, city, egrul_at FROM companies"
            " WHERE coalesce(inn,'') <> ''"
            "   AND (? = '' OR coalesce(egrul_at,'') = '' OR egrul_at < ?"
            "        OR coalesce(ogrn,'') = '')"
            " ORDER BY coalesce(egrul_at,'') ASC, id ASC"
            " LIMIT ?",
            (cutoff, cutoff, limit),
        ).fetchall()
    return [dict(row) for row in rows]


def apply(company_id: int, party, now: str) -> None:
    """Записать в карточку то, что вернул ЕГРЮЛ. Пустым полем не затираем."""
    city = party.city or city_of(party.address)
    region = resolve_region(party.address, party.inn)
    with store.connect() as conn:
        conn.execute(
            "UPDATE companies SET"
            "  ogrn = coalesce(nullif(?, ''), ogrn),"
            "  employees = coalesce(?, employees),"
            "  okved = coalesce(nullif(?, ''), okved),"
            "  city = coalesce(nullif(?, ''), city),"
            "  region = coalesce(nullif(?, ''), region),"
            "  legal_name = coalesce(nullif(?, ''), legal_name),"
            "  legal_status = coalesce(nullif(?, ''), legal_status),"
            "  address = coalesce(nullif(?, ''), address),"
            "  director_name = coalesce(nullif(?, ''), director_name),"
            "  director_post = coalesce(nullif(?, ''), director_post),"
            "  egrul_at = ?"
            " WHERE id = ?",
            (
                party.ogrn,
                party.employee_count,
                party.okved,
                city,
                region,
                party.name,
                party.status,
                party.address,
                party.director_person,
                party.director_post,
                now,
                company_id,
            ),
        )


def propagate() -> tuple[int, int]:
    """Размножить данные ЕГРЮЛ по всем строкам с тем же ИНН и добить город.

    В базе одна компания лежит столько раз, сколько прогонов её встретило.
    Наполнять каждую строку отдельным запросом к DaData — это платить за один
    и тот же ответ десяток раз. Поэтому сначала запрос на ИНН, потом копия
    по всем строкам.

    Второй проход — город и регион из адреса для тех, у кого ИНН нет вовсе
    (заказчики из закупок). Адрес в извещении есть, а разбирать его на каждом
    чтении карточки — работа, которую можно сделать один раз.
    """
    import sqlite3

    with store.connect() as conn:
        copied = conn.execute(
            "UPDATE companies SET"
            "  employees = coalesce(employees, (SELECT c2.employees FROM companies c2"
            "     WHERE c2.inn = companies.inn AND c2.employees IS NOT NULL LIMIT 1)),"
            "  ogrn = coalesce(nullif(ogrn,''), (SELECT c2.ogrn FROM companies c2"
            "     WHERE c2.inn = companies.inn AND coalesce(c2.ogrn,'') <> '' LIMIT 1)),"
            "  okved = coalesce(nullif(okved,''), (SELECT c2.okved FROM companies c2"
            "     WHERE c2.inn = companies.inn AND coalesce(c2.okved,'') <> '' LIMIT 1)),"
            "  city = coalesce(nullif(city,''), (SELECT c2.city FROM companies c2"
            "     WHERE c2.inn = companies.inn AND coalesce(c2.city,'') <> '' LIMIT 1)),"
            "  region = coalesce(nullif(region,''), (SELECT c2.region FROM companies c2"
            "     WHERE c2.inn = companies.inn AND coalesce(c2.region,'') <> '' LIMIT 1)),"
            "  director_name = coalesce(nullif(director_name,''), (SELECT c2.director_name"
            "     FROM companies c2 WHERE c2.inn = companies.inn"
            "     AND coalesce(c2.director_name,'') <> '' LIMIT 1)),"
            "  legal_status = coalesce(nullif(legal_status,''), (SELECT c2.legal_status"
            "     FROM companies c2 WHERE c2.inn = companies.inn"
            "     AND coalesce(c2.legal_status,'') <> '' LIMIT 1))"
            " WHERE coalesce(inn,'') <> ''"
        ).rowcount

    derived = 0
    with store.connect() as conn:
        rows = conn.execute(
            "SELECT id, address FROM companies"
            " WHERE coalesce(address,'') <> '' AND (coalesce(city,'') = ''"
            "       OR coalesce(region,'') = '')"
        ).fetchall()
    for row in rows:
        city = city_of(row["address"])
        region = resolve_region(row["address"], "")
        if not city and not region:
            continue
        with store.connect() as conn:
            conn.execute(
                "UPDATE companies SET city = coalesce(nullif(?, ''), city),"
                " region = coalesce(nullif(?, ''), region) WHERE id = ?",
                (city, region, row["id"]),
            )
        derived += 1
    return copied, derived


def main() -> int:
    parser = argparse.ArgumentParser(description="Наполнение карточек из ЕГРЮЛ")
    parser.add_argument("--limit", type=int, default=50, help="сколько карточек взять")
    parser.add_argument("--ttl-days", type=int, default=180,
                        help="через сколько дней обновлять (0 — никогда)")
    parser.add_argument("--pause", type=float, default=0.25,
                        help="пауза между запросами, секунды")
    parser.add_argument("--dry-run", action="store_true", help="только показать")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s")

    # Без миграции колонок okved/city/region в базе ещё нет: скрипт запускают
    # и на свежей копии, и на рабочей, где схема старше кода.
    store.init_db()

    if not dadata.available():
        print("нет ключа DaData: dadata.local.json или DADATA_API_KEY")
        return 1

    rows = pick(args.limit, args.ttl_days)
    if not rows:
        print("нечего наполнять: у всех карточек с ИНН уже есть данные")
        copied, derived = propagate()
        print(f"размножено по ИНН: {copied}, город из адреса: {derived}")
        return 0

    print(f"карточек к обработке: {len(rows)}")
    done = filled = empty = 0
    for index, row in enumerate(rows, start=1):
        party = dadata.by_inn(row["inn"])
        if party is None:
            empty += 1
            print(f"[{index}/{len(rows)}] {row['name'][:38]:38s} — ЕГРЮЛ не ответил")
            time.sleep(args.pause)
            continue
        if args.dry_run:
            print(
                f"[{index}/{len(rows)}] {row['name'][:30]:30s} → "
                f"ОКВЭД {party.okved or '—'}, {party.city or '—'}, "
                f"{party.director_person or 'без руководителя'}"
            )
        else:
            apply(row["id"], party, datetime.now().isoformat(timespec="seconds"))
            filled += 1
            print(
                f"[{index}/{len(rows)}] {row['name'][:30]:30s} → "
                f"ОКВЭД {party.okved or '—'}, {party.city or '—'}, "
                f"{party.director_person or 'без руководителя'}"
            )
        done += 1
        time.sleep(args.pause)

    print()
    print(f"обработано: {done}, записано: {filled}, без ответа: {empty}")

    if not args.dry_run:
        copied, derived = propagate()
        print(f"размножено по ИНН: {copied}, город из адреса: {derived}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
