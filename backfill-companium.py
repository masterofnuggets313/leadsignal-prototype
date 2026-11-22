"""Добрать телефон и почту в уже собранные карточки.

Зачем отдельный проход. Сбор контактов идёт на другой машине и в другой темп:
сервис закрывает адрес капчей после десятка запросов, поэтому кэш пополняется
порциями. Прогон при этом уже лежит в базе, и пересобирать его целиком ради
одной колонки бессмысленно: это снова дёргает ЕГРЮЛ и сайты.

Скрипт проходит по компаниям, у которых телефона нет, и дописывает найденное
в `company_channels`. Повторный запуск ничего не дублирует.

    python backfill-companium.py --cached-only   # только из кэша, без сети
    python backfill-companium.py --run 46        # один прогон
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from leadgen import companium  # noqa: E402

DB = ROOT / "webapp" / "data.sqlite3"

PHONE_NOTE = (
    "номер опубликован компанией; взят из карточки companium.ru, "
    "первоисточник не проверялся"
)
MAIL_NOTE = (
    "адрес опубликован компанией; взят из карточки companium.ru, "
    "первоисточник не проверялся"
)


def targets(run_id: int) -> list[tuple[int, str, str]]:
    conn = sqlite3.connect(DB)
    sql = (
        "SELECT c.id, c.inn, c.name FROM companies c "
        "WHERE c.inn IS NOT NULL AND c.inn <> '' "
        "AND NOT EXISTS (SELECT 1 FROM company_channels cc "
        "                WHERE cc.company_id = c.id AND cc.kind = 'phone')"
    )
    params: tuple = ()
    if run_id:
        sql += " AND c.run_id = ?"
        params = (run_id,)
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return [(row[0], row[1], row[2]) for row in rows]


def already_at_person(conn: sqlite3.Connection, company_id: int, kind: str,
                      value: str) -> bool:
    """Такой контакт уже стоит у человека этой компании.

    Иначе один и тот же номер появляется в карточке дважды: у ответственного
    лица из извещения и у компании из карточки. Позвонить можно по одному, а
    выглядит это как два разных контакта.
    """
    row = conn.execute(
        "SELECT 1 FROM channels ch JOIN people p ON ch.person_id = p.id "
        "WHERE p.company_id = ? AND ch.kind = ? AND ch.value = ? LIMIT 1",
        (company_id, kind, value),
    ).fetchone()
    return row is not None


def add_channel(conn: sqlite3.Connection, company_id: int, kind: str, value: str,
                url: str, note: str, strength: int) -> None:
    today = date.today().isoformat()
    conn.execute(
        "INSERT INTO company_channels"
        " (company_id, kind, value, source_kind, source_url, is_valid, strength,"
        "  check_note, found_at, last_checked_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?)",
        (company_id, kind, value, "companium", url, 1, strength, note, today, today),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Добрать контакты в собранные карточки")
    parser.add_argument("--run", type=int, default=0, help="только этот прогон")
    parser.add_argument("--cached-only", action="store_true", help="не ходить в сеть")
    parser.add_argument("--limit", type=int, default=0, help="сколько компаний обработать")
    args = parser.parse_args()

    queue = targets(args.run)
    if args.limit:
        queue = queue[: args.limit]
    print(f"компаний без телефона: {len(queue)}")

    conn = sqlite3.connect(DB)
    got_phone = got_mail = 0
    skipped = 0
    for index, (company_id, inn, name) in enumerate(queue, start=1):
        card = companium.read_cache(inn) if args.cached_only else companium.lookup(inn)
        if card is None:
            skipped += 1
            continue
        if not card.has_contacts:
            skipped += 1
            continue
        if card.phone() and not already_at_person(conn, company_id, "phone", card.phone()):
            add_channel(conn, company_id, "phone", card.phone(), card.url, PHONE_NOTE, 2)
            got_phone += 1
        if card.email() and not already_at_person(conn, company_id, "email", card.email()):
            add_channel(conn, company_id, "email", card.email(), card.url, MAIL_NOTE, 1)
            got_mail += 1
        if index % 25 == 0:
            conn.commit()
            print(f"  {index} из {len(queue)}: телефонов {got_phone}")
    conn.commit()
    conn.close()

    print(f"\nтелефонов добавлено: {got_phone}, адресов: {got_mail}, без данных: {skipped}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
