#!/usr/bin/env python3
"""Доступы к продукту: завести, показать, отозвать.

Заказчик присылает почту — вы заводите доступ и отдаёте пароль. Пароль
показывается один раз и больше нигде не хранится: в базе только хеш.
Забыли — не «посмотреть», а «выдать новый», и это правильно.

    python users.py add client@example.com
    python users.py add me@example.com --note "свой доступ"
    python users.py list
    python users.py passwd client@example.com
    python users.py remove client@example.com
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "webapp"))

import auth  # noqa: E402
import store  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Доступы LeadSignal")
    sub = parser.add_subparsers(dest="cmd", required=True)

    add = sub.add_parser("add", help="завести доступ и выдать пароль")
    add.add_argument("email")
    add.add_argument("--password", default="", help="свой пароль вместо сгенерированного")
    add.add_argument("--note", default="", help="пометка: кто это")

    pas = sub.add_parser("passwd", help="выдать новый пароль")
    pas.add_argument("email")
    pas.add_argument("--password", default="")

    rem = sub.add_parser("remove", help="отозвать доступ")
    rem.add_argument("email")

    sub.add_parser("list", help="кто имеет доступ")

    args = parser.parse_args()

    store.init_db()
    auth.init()

    if args.cmd == "add":
        try:
            password = auth.add_user(args.email, args.password, args.note)
        except ValueError as exc:
            print(f"ошибка: {exc}")
            return 1
        print()
        print(f"  доступ выдан: {auth.normalize_email(args.email)}")
        print(f"  пароль:       {password}")
        print()
        print("  Пароль показывается один раз и не хранится в открытом виде.")
        print("  Передайте его заказчику и попросите сменить при первом входе.")
        return 0

    if args.cmd == "passwd":
        try:
            password = auth.set_password(args.email, args.password)
        except ValueError as exc:
            print(f"ошибка: {exc}")
            return 1
        print(f"новый пароль для {auth.normalize_email(args.email)}: {password}")
        return 0

    if args.cmd == "remove":
        if auth.delete_user(args.email):
            print(f"доступ отозван: {auth.normalize_email(args.email)}")
            return 0
        print("такого адреса в списке нет")
        return 1

    rows = auth.list_users()
    if not rows:
        print("доступов нет")
        return 0
    print(f"{'почта':34s} {'выдан':12s} {'входил':12s} пометка")
    for row in rows:
        print(
            f"{row['email']:34s} {(row['created_at'] or '')[:10]:12s} "
            f"{(row['last_login_at'] or '—')[:10]:12s} {row['note'] or ''}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
