#!/usr/bin/env python3
"""Вход userbot'а в Telegram без интерактивного терминала.

Штатный `telegram_login.py` вызывает `client.start()`, который читает код из
stdin. Когда команда запускается не из живого терминала, это не работает.
Здесь вход разбит на два шага, и состояние между ними лежит в файле.

    python telegram_login_vps.py --send              # отправить код в приложение
    python telegram_login_vps.py --code 12345        # ввести код
    python telegram_login_vps.py --code 12345 --password ...   # если включён 2FA
    python telegram_login_vps.py --whoami            # проверить, кто вошёл

Код приходит в приложение Telegram на телефоне, а не в SMS: аккаунт уже
зарегистрирован. Файл состояния удаляется после успешного входа.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

from leadgen.telegram_userbot import credentials, network_reachable  # noqa: E402

STATE = BASE / ".telegram_login_state.json"


def _client(creds: dict):
    # Именно sync-обёртка: у асинхронного клиента connect() возвращает корутину,
    # и обращение к её полям падает с AttributeError.
    from telethon.sync import TelegramClient

    return TelegramClient(creds["session"], creds["api_id"], creds["api_hash"])


def send(creds: dict, force_sms: bool = False) -> int:
    if not creds["phone"]:
        print("Не указан телефон: заполни phone в telegram.local.json")
        return 1
    client = _client(creds)
    client.connect()
    try:
        sent = client.send_code_request(creds["phone"], force_sms=force_sms)
    except Exception as exc:  # noqa: BLE001 — нужен внятный текст, а не трейс
        print(f"Код не отправлен: {type(exc).__name__}: {exc}")
        client.disconnect()
        return 1
    STATE.write_text(
        json.dumps(
            {
                "phone": creds["phone"],
                "phone_code_hash": sent.phone_code_hash,
                "type": type(sent.type).__name__,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    print(f"Код отправлен на {creds['phone']} ({type(sent.type).__name__}).")
    print("Введи его: python telegram_login_vps.py --code <код>")
    client.disconnect()
    return 0


def sign_in(creds: dict, code: str, password: str | None) -> int:
    from telethon.errors import SessionPasswordNeededError

    if not STATE.exists():
        print("Нет состояния: сначала --send")
        return 1
    state = json.loads(STATE.read_text(encoding="utf-8"))

    client = _client(creds)
    client.connect()
    try:
        client.sign_in(
            phone=state["phone"],
            code=code,
            phone_code_hash=state["phone_code_hash"],
        )
    except SessionPasswordNeededError:
        if not password:
            print("Включена двухфакторка. Нужен пароль: --password <пароль>")
            client.disconnect()
            return 2
        client.sign_in(password=password)
    except Exception as exc:  # noqa: BLE001
        print(f"Вход не выполнен: {type(exc).__name__}: {exc}")
        client.disconnect()
        return 1

    me = client.get_me()
    print(f"Вошли как: {me.first_name or ''} {me.last_name or ''} @{me.username or me.id}")
    print(f"Сессия: {creds['session']}.session")
    client.disconnect()
    STATE.unlink(missing_ok=True)
    return 0


def whoami(creds: dict) -> int:
    from telethon.sync import TelegramClient

    client = TelegramClient(creds["session"], creds["api_id"], creds["api_hash"])
    client.connect()
    try:
        me = client.get_me()
    except Exception:  # noqa: BLE001 — не авторизован, это ожидаемо
        me = None
    if me is None:
        print("Сессии нет: userbot не авторизован")
        client.disconnect()
        return 1
    print(f"Авторизован как: {me.first_name or ''} {me.last_name or ''} @{me.username or me.id}")
    client.disconnect()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Вход userbot'а без терминала")
    parser.add_argument("--send", action="store_true", help="отправить код")
    parser.add_argument("--sms", action="store_true", help="просить код по SMS, а не в приложение")
    parser.add_argument("--code", help="код из Telegram")
    parser.add_argument("--password", help="пароль двухфакторной аутентификации")
    parser.add_argument("--whoami", action="store_true", help="кто авторизован в сессии")
    args = parser.parse_args()

    creds = credentials()
    if creds is None:
        print("Нет api_id/api_hash в telegram.local.json")
        return 1

    ok, note = network_reachable()
    if not ok:
        print(f"Сеть не пускает к Telegram: {note}")
        return 1

    if args.send:
        return send(creds, force_sms=args.sms)
    if args.code:
        return sign_in(creds, args.code, args.password)
    if args.whoami:
        return whoami(creds)
    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
