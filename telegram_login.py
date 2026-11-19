#!/usr/bin/env python3
"""Первичный вход userbot'а в Telegram и диагностика.

    python telegram_login.py --check     # только проверить готовность
    python telegram_login.py             # войти: спросит код из Telegram

Запускать на своей машине или на VPS, где есть доступ к Telegram.
В закрытой сети дата-центры Telegram недоступны — скрипт скажет это прямо
и не будет делать вид, что вход прошёл.

Что нужно заранее:
  1. api_id и api_hash с https://my.telegram.org → API development tools
  2. номер телефона, на который зарегистрирован аккаунт
  3. положить их в telegram.local.json:

     {"api_id": 123456, "api_hash": "abcdef...", "phone": "+79001234567"}
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

from leadgen.telegram_userbot import (  # noqa: E402
    CONFIG_PATH,
    available,
    credentials,
    network_reachable,
    telethon_installed,
)


def diagnose() -> bool:
    print("Диагностика userbot'а\n")

    installed = telethon_installed()
    print(f"  Telethon:        {'установлен' if installed else 'НЕТ (pip install telethon)'}")

    creds = credentials()
    if creds:
        print(f"  api_id:          {creds['api_id']}")
        print(f"  api_hash:        {creds['api_hash'][:6]}…{creds['api_hash'][-4:]}")
        print(f"  телефон:         {creds['phone'] or 'не указан'}")
        print(f"  файл сессии:     {creds['session']}.session")
    else:
        print(f"  api_id/api_hash: НЕТ ({CONFIG_PATH.name} не найден или пуст)")

    ok, note = network_reachable()
    print(f"  сеть до Telegram: {'есть' if ok else 'НЕТ'} — {note}")

    ready, reason = available()
    print(f"\n  Итог: {'готов к работе' if ready else 'не готов — ' + reason}")
    return ready


def login() -> int:
    if not telethon_installed():
        print("Telethon не установлен: pip install telethon")
        return 1

    creds = credentials()
    if creds is None:
        print(f"Нет api_id/api_hash. Создайте {CONFIG_PATH.name}:")
        print('  {"api_id": 123456, "api_hash": "…", "phone": "+79001234567"}')
        return 1

    ok, note = network_reachable()
    if not ok:
        print(f"Сеть не пускает: {note}")
        print("Запустите этот скрипт там, где Telegram доступен (домашняя сеть, VPS).")
        return 1

    from telethon.sync import TelegramClient

    print(f"Вход в аккаунт {creds['phone'] or '(номер не указан)'}")
    print("Telegram пришлёт код в приложение — введите его ниже.\n")
    client = TelegramClient(creds["session"], creds["api_id"], creds["api_hash"])
    client.start(phone=creds["phone"] or None)

    me = client.get_me()
    print(f"\nВошли как: {me.first_name or ''} {me.last_name or ''} @{me.username or me.id}")
    print(f"Файл сессии: {creds['session']}.session")
    print("\nТеперь пайплайн сможет проверять хендлы и искать людей.")
    client.disconnect()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Вход userbot'а в Telegram")
    parser.add_argument("--check", action="store_true", help="только диагностика")
    args = parser.parse_args()

    ready = diagnose()
    if args.check:
        return 0 if ready else 1
    print()
    return login()


if __name__ == "__main__":
    raise SystemExit(main())
