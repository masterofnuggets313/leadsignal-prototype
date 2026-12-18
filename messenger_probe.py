#!/usr/bin/env python3
"""Мессенджеры без интерфейса: WhatsApp и MAX через headless-браузер.

Зачем это здесь. Telegram мы уже читаем через Telethon — аккаунт отвечает на
вопрос «есть ли такой номер в Telegram» и отдаёт профиль. У WhatsApp и MAX
открытого API для этого нет, но у них есть веб-версии, и человек проверяет
номер ровно так же: вводит его и смотрит, открылся чат или ошибка.

Этот скрипт делает то же самое, но без окна: держит залогиненный профиль
браузера и повторяет действия человека. Один раз нужно войти руками (QR или
код из SMS) — дальше сессия хранится в profiles/<мессенджер>.

Режимы:

    messenger_probe.py whatsapp-login
    messenger_probe.py whatsapp-check 79000000001 79000000002
    messenger_probe.py max-login
    messenger_probe.py max-check 79000000001

Результат — JSON в stdout: {"79000000001": {"exists": true, "title": "..."}}
или {"error": "..."} если сессии нет.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
PROFILES = BASE / "profiles"
OUT = BASE / "out"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


def _open(pw, name: str):
    """Персистентный контекст: куки и сессия живут между запусками."""
    PROFILES.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    return pw.chromium.launch_persistent_context(
        user_data_dir=str(PROFILES / name),
        headless=True,
        channel="chromium",
        args=["--no-sandbox", "--disable-dev-shm-usage"],
        user_agent=UA,
        locale="ru-RU",
        viewport={"width": 1280, "height": 800},
    )


# ---------------------------------------------------------------- WhatsApp

WA_HOME = "https://web.whatsapp.com"
WA_INVALID = (
    "phone number shared via url is invalid",
    "не зарегистрирован",
    "недействительн",
    "is not on whatsapp",
)


def whatsapp_login(timeout: int = 240) -> int:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        ctx = _open(pw, "whatsapp")
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(WA_HOME, timeout=60000)
        shot = OUT / "wa_qr.png"
        deadline = time.time() + timeout
        shown = False
        while time.time() < deadline:
            page.wait_for_timeout(2500)
            if page.query_selector("#pane-side"):
                print(json.dumps({"ok": True, "state": "logged_in"}, ensure_ascii=False))
                ctx.close()
                return 0
            # QR в WhatsApp живёт около двадцати секунд и перерисовывается.
            # Скриншот обновляем на каждом круге, чтобы человек сканировал
            # свежий код, а не тот, что истёк минуту назад.
            try:
                page.screenshot(path=str(shot))
            except Exception:
                pass
            if not shown and page.query_selector("canvas"):
                shown = True
                print(f"QR сохранён: {shot} — отсканируйте в WhatsApp (Связанные устройства)", flush=True)
        page.screenshot(path=str(shot))
        print(json.dumps({"ok": False, "state": "timeout", "qr": str(shot)}, ensure_ascii=False))
        ctx.close()
        return 1


def whatsapp_check(numbers: list[str], wait_ms: int = 6000) -> int:
    from playwright.sync_api import sync_playwright

    out: dict[str, dict] = {}
    with sync_playwright() as pw:
        ctx = _open(pw, "whatsapp")
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(WA_HOME, timeout=60000)
        # Список чатов грузится не мгновенно: четыре секунды — мало, и проверка
        # честно отвечала «нет сессии» на живом профиле.
        try:
            page.wait_for_selector("#pane-side", timeout=45000)
        except Exception:
            ctx.close()
            print(json.dumps({"error": "нет сессии WhatsApp — выполните whatsapp-login"}, ensure_ascii=False))
            return 1
        for raw in numbers:
            number = "".join(ch for ch in raw if ch.isdigit())
            if not number:
                continue
            try:
                page.goto(f"{WA_HOME}/send?phone={number}", timeout=60000)
                page.wait_for_timeout(wait_ms)
                body = (page.inner_text("body") or "").lower()
                if any(marker in body for marker in WA_INVALID):
                    out[raw] = {"exists": False, "title": ""}
                    continue
                title = ""
                try:
                    header = page.query_selector("#main header")
                    if header:
                        lines = [x.strip() for x in (header.inner_text() or "").split("\n") if x.strip()]
                        title = lines[0][:80] if lines else ""
                except Exception:
                    title = ""
                out[raw] = {"exists": True, "title": title}
            except Exception as exc:  # noqa: BLE001
                out[raw] = {"error": f"{type(exc).__name__}: {exc}"[:120]}
        ctx.close()
    print(json.dumps(out, ensure_ascii=False))
    return 0


def whatsapp_pair(number: str, timeout: int = 600) -> int:
    """Вход по номеру телефона: код на экране, ввод на телефоне.

    Надёжнее QR: код живёт несколько минут, а не двадцать секунд, и его можно
    успеть ввести руками. На телефоне: Связанные устройства → Связывание
    устройства → «Связать по номеру телефона» → этот код.
    """
    import re

    from playwright.sync_api import sync_playwright

    digits = "".join(ch for ch in number if ch.isdigit())
    if digits.startswith("7") and len(digits) == 11:
        digits = digits[1:]
    with sync_playwright() as pw:
        ctx = _open(pw, "whatsapp")
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(WA_HOME, timeout=60000)
        page.wait_for_selector("canvas", timeout=40000)
        page.wait_for_timeout(1000)
        loc = page.get_by_text("Войти по номеру телефона", exact=True)
        box = loc.first.bounding_box()
        page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.wait_for_timeout(2000)
        inp = page.query_selector("input[type=text]")
        inp.fill(digits)
        page.wait_for_timeout(500)
        page.get_by_text("Далее", exact=True).first.click()
        page.wait_for_timeout(5000)
        text = page.inner_text("body") or ""
        match = re.search(
            r"([A-Z0-9])\s+([A-Z0-9])\s+([A-Z0-9])\s+([A-Z0-9])\s*-\s*"
            r"([A-Z0-9])\s+([A-Z0-9])\s+([A-Z0-9])\s+([A-Z0-9])", text
        )
        code = "-".join(["".join(match.groups()[:4]), "".join(match.groups()[4:])]) if match else ""
        print(json.dumps({"state": "code", "code": code}, ensure_ascii=False), flush=True)
        page.screenshot(path=str(OUT / "wa_pair.png"))
        deadline = time.time() + timeout
        while time.time() < deadline:
            page.wait_for_timeout(4000)
            if page.query_selector("#pane-side"):
                print(json.dumps({"ok": True, "state": "logged_in"}, ensure_ascii=False), flush=True)
                ctx.close()
                return 0
        print(json.dumps({"ok": False, "state": "timeout"}, ensure_ascii=False), flush=True)
        ctx.close()
        return 1


# --------------------------------------------------------------------- MAX

MAX_HOME = "https://web.max.ru"


def max_login(timeout: int = 240) -> int:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        ctx = _open(pw, "max")
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(MAX_HOME, timeout=60000)
        page.wait_for_timeout(8000)
        shot = OUT / "max_qr.png"
        page.screenshot(path=str(shot))
        print(f"страница входа MAX сохранена: {shot}", flush=True)
        deadline = time.time() + timeout
        while time.time() < deadline:
            page.wait_for_timeout(4000)
            body = (page.inner_text("body") or "").lower()
            if "войдите" not in body and "qr-код" not in body:
                print(json.dumps({"ok": True, "state": "logged_in"}, ensure_ascii=False))
                ctx.close()
                return 0
            page.screenshot(path=str(shot))
        print(json.dumps({"ok": False, "state": "timeout", "qr": str(shot)}, ensure_ascii=False))
        ctx.close()
        return 1


def max_check(numbers: list[str]) -> int:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        ctx = _open(pw, "max")
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(MAX_HOME, timeout=60000)
        page.wait_for_timeout(6000)
        body = (page.inner_text("body") or "").lower()
        if "войдите" in body:
            ctx.close()
            print(json.dumps({"error": "нет сессии MAX — выполните max-login"}, ensure_ascii=False))
            return 1
        ctx.close()
    print(json.dumps({"error": "проверка номеров в MAX ещё не разобрана: нужна живая сессия"}, ensure_ascii=False))
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="WhatsApp/MAX через headless-браузер")
    parser.add_argument("mode", choices=[
        "whatsapp-login", "whatsapp-check", "whatsapp-pair", "max-login", "max-check",
    ])
    parser.add_argument("numbers", nargs="*")
    parser.add_argument("--timeout", type=int, default=240)
    args = parser.parse_args()

    if args.mode == "whatsapp-login":
        return whatsapp_login(args.timeout)
    if args.mode == "whatsapp-pair":
        if not args.numbers:
            print(json.dumps({"error": "нужен номер: whatsapp-pair +7..."}, ensure_ascii=False))
            return 1
        return whatsapp_pair(args.numbers[0], args.timeout)
    if args.mode == "whatsapp-check":
        return whatsapp_check(args.numbers)
    if args.mode == "max-login":
        return max_login(args.timeout)
    return max_check(args.numbers)


if __name__ == "__main__":
    raise SystemExit(main())
