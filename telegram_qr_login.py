#!/usr/bin/env python3
"""Вход userbot'а по QR-коду — когда код в приложение не доходит.

Telegram отдаёт код только в авторизованную сессию (`SentCodeTypeApp`), а
`force_sms` в Telethon 1.46 объявлен устаревшим и ничего не делает. Если
сервисный чат «Telegram» недоступен или уведомление потерялось, остаётся вход
по QR: телефон сканирует картинку, код не нужен вовсе.

    tmux new -d -s qr '/opt/leadgen/.venv/bin/python telegram_qr_login.py'

Скрипт обновляет картинку каждые 25 секунд (токен живёт около 30) и пишет
состояние в qr_status.txt. Картинка — qr.png рядом со скриптом.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

from leadgen.telegram_userbot import credentials  # noqa: E402

QR_PNG = BASE / "qr.png"
STATUS = BASE / "qr_status.txt"


def render(url: str) -> None:
    import qrcode

    # ASCII прямо в терминал: по ssh картинку не открыть, а scp-ить файл ради
    # одного сканирования — лишний шаг. Печатаем до сохранения файла, чтобы код
    # появился сразу.
    ascii_qr = qrcode.QRCode(border=1, box_size=1)
    ascii_qr.add_data(url)
    ascii_qr.make(fit=True)
    ascii_qr.print_ascii(invert=True)

    # Файл остаётся запасным вариантом: если терминал мелкий и код «плывёт»,
    # картинку можно забрать по scp и открыть на телефоне.
    qr = qrcode.QRCode(border=4, box_size=10)
    qr.add_data(url)
    qr.make(fit=True)
    qr.make_image().save(QR_PNG)


def status(text: str) -> None:
    STATUS.write_text(text, encoding="utf-8")
    print(text, flush=True)


async def run(password: str | None, seconds: int, session: str | None = None) -> int:
    from telethon import TelegramClient
    from telethon.errors import SessionPasswordNeededError

    creds = credentials()
    if creds is None:
        status("нет api_id/api_hash")
        return 1

    # Файл сессии можно задать отдельно: `api_id` принадлежит приложению, а не
    # аккаунту, поэтому второй аккаунт входит тем же ключом, но в свой файл.
    # Без этого скрипт видел готовую сессию первого аккаунта и выходил.
    target = session or creds["session"]
    client = TelegramClient(target, creds["api_id"], creds["api_hash"])
    await client.connect()

    if await client.is_user_authorized():
        me = await client.get_me()
        status(f"уже авторизован: @{me.username or me.id} (сессия {target})")
        await client.disconnect()
        return 0

    qr = await client.qr_login()
    render(qr.url)
    status(f"сессия {target}: ждёт сканирования")

    deadline = seconds
    while deadline > 0:
        try:
            await qr.wait(timeout=25)
            break
        except asyncio.TimeoutError:
            deadline -= 25
            try:
                await qr.recreate()
                render(qr.url)
                status(f"токен обновлён, осталось {max(deadline, 0)} с")
            except Exception as exc:  # noqa: BLE001
                status(f"обновление не удалось: {type(exc).__name__}: {exc}")
                await client.disconnect()
                return 1
        except SessionPasswordNeededError:
            if not password:
                status("нужен пароль двухфакторки: --password <пароль>")
                await client.disconnect()
                return 2
            await client.sign_in(password=password)
            break
    else:
        status("время вышло, QR не отсканирован")
        await client.disconnect()
        return 1

    me = await client.get_me()
    status(f"вход выполнен: {me.first_name or ''} {me.last_name or ''} @{me.username or me.id}")
    await client.disconnect()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Вход по QR")
    parser.add_argument("--password", help="пароль двухфакторной аутентификации")
    parser.add_argument("--seconds", type=int, default=600, help="сколько ждать сканирования")
    parser.add_argument(
        "--session",
        help="файл сессии (по умолчанию из telegram.local.json). "
             "Для второго аккаунта укажите свой путь",
    )
    args = parser.parse_args()
    return asyncio.run(run(args.password, args.seconds, args.session))


if __name__ == "__main__":
    raise SystemExit(main())
