"""Вход в companium.ru руками: одна проверка вместо капчи на весь сбор.

Сервис закрывает адрес капчей после десятка запросов, и пройти её может только
человек. Автоматика не проходит: проверяется и браузер без окна, и обычные
запросы с сервера. Зато после одного пройденного входа сервис выдаёт сессию,
и дальше карточки открываются обычными запросами.

Что делает скрипт: открывает окно браузера на странице сервиса и ждёт, пока
проверка пройдёт. Человеку достаточно один раз нажать «Я не робот». После
этого куки сохраняются в `data/cache/companium-session.json`, и сбор идёт
с ними.

    python companium-login.py

Окно закроется само, когда появится карточка компании. Если проверка не
появилась и страница открылась сразу, скрипт сохранит сессию через 5 секунд.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from playwright.sync_api import sync_playwright  # noqa: E402

from leadgen import companium  # noqa: E402

START_URL = "https://companium.ru/search?query=6658582856"  # ПИК КЛИНИНГ
CAPTCHA_MARK = "подтвердите, что вы человек"


def main() -> int:
    print("Открываю окно браузера. Если появится проверка, нажмите «Я не робот».")
    print("Окно закрывать не надо: оно закроется само, когда проверка пройдет.")
    print("Жду до 10 минут.\n")

    with sync_playwright() as play:
        browser = play.chromium.launch(headless=False, args=["--start-maximized"])
        context = browser.new_context(
            locale="ru-RU",
            viewport=None,
            user_agent=companium.HEADERS["User-Agent"],
        )
        page = context.new_page()
        try:
            page.goto(START_URL, wait_until="domcontentloaded", timeout=60000)
        except Exception as exc:  # noqa: BLE001 — окно важнее ошибки
            print(f"страница не открылась сразу: {type(exc).__name__}")

        deadline = time.time() + 600
        passed = False
        while time.time() < deadline:
            title = (page.title() or "").lower()
            body = ""
            try:
                body = page.content()[:4000].lower()
            except Exception:  # noqa: BLE001
                pass
            if CAPTCHA_MARK not in title and CAPTCHA_MARK not in body:
                passed = True
                break
            page.wait_for_timeout(2000)

        if not passed:
            print("Проверка не пройдена за 10 минут. Запустите скрипт заново.")
            browser.close()
            return 1

        # Даём странице дорисоваться и сохраняем куки.
        page.wait_for_timeout(1500)
        companium.SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
        context.storage_state(path=str(companium.SESSION_FILE))
        print(f"Проверка пройдена. Сессия сохранена: {companium.SESSION_FILE.name}")
        print("Куки лежат в файле, поэтому окно можно закрывать: вход не потеряется.")

        # Сразу проверяем сессию, пока окно открыто. Так видно, что дело
        # именно в проверке, а не в чем-то ещё.
        card = companium.lookup("6658582856", use_cache=False)
        if card.has_contacts:
            phone = companium.pretty_phone(card.phone()) if card.phone() else "нет"
            print(f"Проверка на ПИК КЛИНИНГ: телефон {phone}, почта {card.email() or 'нет'}")
            print("Можно собирать: python warm-companium.py --local")
            ok = 0
        else:
            print(f"Карточка пока не отдалась: {card.note}")
            print("Скорее всего адрес ещё держат. Запустите скрипт ещё раз позже.")
            ok = 1
        browser.close()
    return ok


if __name__ == "__main__":
    raise SystemExit(main())
