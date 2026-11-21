#!/usr/bin/env python3
"""Сбор контактов из закупок ЕИС.

Запускать на машине, у которой есть обычный доступ в интернет: zakupki.gov.ru
не отвечает с датацентровых адресов, поэтому на VPS этот шаг не работает и
вынесен отдельной командой. Результат — JSON, его читает пайплайн.

    python tenders_fetch.py --query "логистика" --law 223 --pages 3 --limit 30
    python tenders_fetch.py --query "медицинское оборудование" --law 44 --csv
    python tenders_fetch.py --show data/tenders.json

Флаг `--csv` дополнительно пишет `data/companies.csv` для режима
`sources.signals: list` — на случай, когда нужен обычный обход сайтов.
"""
from __future__ import annotations

import argparse
import csv
import logging
import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

from leadgen import tenders  # noqa: E402


def resolve_path(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else (BASE / path)


def print_table(notices: list[tenders.Notice]) -> None:
    """Короткая сводка: что собрали и с каким контактом."""
    if not notices:
        print("ничего не собрано")
        return
    with_contact = sum(1 for n in notices if n.has_contact)
    with_email = sum(1 for n in notices if n.email)
    with_phone = sum(1 for n in notices if n.phone)
    with_fio = sum(1 for n in notices if len(n.contact_person.split()) >= 3)
    print(f"\nзакупок:            {len(notices)}")
    print(f"с контактом:        {with_contact}")
    print(f"с почтой:           {with_email}")
    print(f"с телефоном:        {with_phone}")
    print(f"с ФИО полностью:    {with_fio}")
    print()
    for notice in notices:
        print(f"{notice.reg_number} · {notice.law}-ФЗ · {notice.customer[:52]}")
        print(f"   {notice.contact_person or 'без ФИО'} · {notice.email or 'без почты'} · {notice.phone or 'без телефона'}")
        if notice.subject:
            print(f"   {notice.subject[:110]}")


def write_companies(notices: list[tenders.Notice], path: Path) -> Path:
    """Список заказчиков в формате `data/companies.csv`.

    Домен здесь пустой: у заказчика из ЕИС его нет, и выдумывать его нельзя.
    Обход сайта по такому списку не пойдёт, зато режим `list` покажет контакты
    из извещений.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["name", "site", "inn", "city", "segment"])
        for notice in notices:
            writer.writerow([
                notice.customer or notice.placement_org,
                "",
                notice.customer_inn,
                "",
                notice.subject[:80],
            ])
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description="Контакты ЛПР из извещений ЕИС")
    parser.add_argument("--query", default="", help="поисковый запрос по закупкам")
    parser.add_argument(
        "--segments", default="",
        help="несколько ниш через точку с запятой: соберет по каждой и склеит",
    )
    parser.add_argument("--per-segment", type=int, default=10)
    parser.add_argument("--law", default="44", choices=["44", "223"])
    parser.add_argument("--pages", type=int, default=1)
    parser.add_argument("--limit", type=int, default=0, help="0 — все со страниц")
    parser.add_argument("--region", default="", help="код региона ЕИС, если нужен")
    parser.add_argument("--delay", type=float, default=1.5)
    parser.add_argument("--timeout", type=int, default=25)
    parser.add_argument("--out", default="data/tenders.json")
    parser.add_argument(
        "--ca-bundle", default="",
        help="файл с корневым сертификатом Минцифры (иначе TENDERS_CA_BUNDLE)",
    )
    parser.add_argument(
        "--insecure", action="store_true",
        help="не проверять сертификат портала (данные публичные и только читаются)",
    )
    parser.add_argument("--csv", action="store_true", help="писать data/companies.csv")
    parser.add_argument("--unique", action="store_true", help="одна закупка на заказчика")
    parser.add_argument("--show", default="", help="показать ранее собранный файл")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(levelname)s %(message)s",
    )

    if args.show:
        notices = tenders.load(resolve_path(args.show))
        print_table(notices)
        return 0 if notices else 1

    if not args.query and not args.segments:
        parser.error("нужен --query, --segments или --show")

    if args.ca_bundle:
        os.environ["TENDERS_CA_BUNDLE"] = str(resolve_path(args.ca_bundle))
    if args.insecure:
        print(
            "внимание: проверка сертификата отключена. Подмена ответа портала "
            "в этом режиме не будет замечена.",
            file=sys.stderr,
        )

    if args.segments:
        # Демо-база по нишам: собираем по каждой отдельно и склеиваем. Ниша
        # сохраняется в самом извещении, поэтому в интерфейсе можно отобрать
        # нужную, не пересобирая файл.
        notices = []
        seen: set[str] = set()
        for niche in [part.strip() for part in args.segments.split(";") if part.strip()]:
            print(f"ниша: {niche}", file=sys.stderr)
            batch = tenders.fetch(
                niche,
                law=args.law,
                pages=args.pages,
                delay=args.delay,
                limit=args.per_segment,
                region=args.region,
                timeout=args.timeout,
                verify=not args.insecure,
            )
            fresh = [n for n in batch if n.reg_number not in seen]
            seen.update(n.reg_number for n in fresh)
            notices.extend(fresh)
            print(f"  собрано {len(fresh)} из {len(batch)}", file=sys.stderr)
    else:
        notices = tenders.fetch(
            args.query,
            law=args.law,
            pages=args.pages,
            delay=args.delay,
            limit=args.limit,
            region=args.region,
            timeout=args.timeout,
            verify=not args.insecure,
        )
    if args.unique:
        before = len(notices)
        notices = tenders.unique_customers(notices)
        print(f"заказчиков: {len(notices)} из {before} извещений")

    path = tenders.save(resolve_path(args.out), notices)
    print_table(notices)
    print(f"\njson: {path}")
    if args.csv:
        print(f"csv:  {write_companies(notices, resolve_path('data/companies.csv'))}")
    return 0 if notices else 1


if __name__ == "__main__":
    raise SystemExit(main())
