"""Проверки защиты от падения на необязательных зависимостях.

Сценарий, который здесь зафиксирован, был настоящим дефектом: в
`requirements.txt` Telethon указан как опциональный (`# telethon>=1.36`),
в `config.yaml` — `userbot: true`. На сайте находится мобильный номер,
пайплайн идёт его разрешать в Telegram, `resolve_phones` внутри импортирует
Telethon — и `ModuleNotFoundError` вылетает наружу. Компания обрабатывается
целиком заново: уже собранный сайт, люди и почты теряются.

Правильное поведение: телефоны — дополнительный канал. Нет Telethon — нет
телефонов, остальное на месте.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from leadgen import telegram_userbot  # noqa: E402
from leadgen.models import Company  # noqa: E402
from leadgen.pipeline import Pipeline  # noqa: E402


def make_pipeline() -> Pipeline:
    cfg = {
        "sources": {"website": False, "egrul": "off", "userbot": True,
                    "email_patterns": False, "render": False},
        "verify": {"email_smtp": False},
        "limits": {"http_timeout": 5, "team_pages_per_site": 1,
                   "request_delay": 0, "max_candidates_per_company": 5},
        "scoring": {"weights": {"source_agreement": 0.35, "role_match": 0.25,
                                "channel_validity": 0.25, "recency": 0.15},
                    "min_sources_for_full_score": 2,
                    "score_cap_below_min_sources": 0.5,
                    "accept_threshold": 0.7},
    }
    pipe = Pipeline(cfg)
    pipe.website.company_phones = {
        "79991234567": {"phone": "79991234567", "url": "https://acme.ru/contacts"}
    }
    return pipe


def main() -> int:
    checks: list[tuple[str, bool]] = []

    original_available = telegram_userbot.available
    original_resolve = telegram_userbot.resolve_phones
    original_remote = telegram_userbot.remote_command

    # --- 1. Telethon нет: каналы собираются, падения нет ------------------
    called: list = []

    def boom(numbers, timeout=240):
        called.append(numbers)
        raise ModuleNotFoundError("No module named 'telethon'")

    telegram_userbot.available = lambda refresh=False: (False, "Telethon не установлен")
    telegram_userbot.remote_command = lambda: ""
    telegram_userbot.resolve_phones = boom

    try:
        channels = make_pipeline()._company_channels(Company(name="Acme", site="acme.ru"))
    except Exception as exc:  # noqa: BLE001
        channels = None
        checks.append((f"обработка компании выжила ({type(exc).__name__})", False))

    checks.append(("каналы собраны без Telethon", channels is not None))
    checks.append(("resolve_phones даже не вызван", called == []))

    # --- 2. Telethon есть: номер превращается в канал ---------------------
    telegram_userbot.available = lambda refresh=False: (True, "userbot готов")
    telegram_userbot.resolve_phones = lambda numbers, timeout=240: {
        numbers[0]: {"user_id": 1, "username": "petrov", "title": "Иван Петров", "kind": "user"}
    }

    try:
        channels = make_pipeline()._company_channels(Company(name="Acme", site="acme.ru"))
    except Exception as exc:  # noqa: BLE001
        channels = None
        checks.append((f"рабочий путь не сломан ({type(exc).__name__})", False))

    values = [c.value for c in (channels or [])]
    checks.append(("телеграм из номера найден", "petrov" in values))
    checks.append(("источник канала — телефон",
                   any(c.source_kind == "phone" for c in (channels or []))))

    # --- 3. Удалённый режим не зависит от локальной проверки -------------
    telegram_userbot.available = lambda refresh=False: (False, "нет локальной сессии")
    telegram_userbot.remote_command = lambda: "ssh telegram-host /opt/leadgen/tg_find.py"
    ready, note = Pipeline._userbot_ready(telegram_userbot)
    checks.append(("удалённый userbot считается готовым", ready))
    checks.append(("причина названа", "удалённый" in note))

    telegram_userbot.available = original_available
    telegram_userbot.resolve_phones = original_resolve
    telegram_userbot.remote_command = original_remote

    failed = [name for name, ok in checks if not ok]
    for name, ok in checks:
        print(f"  {'ok' if ok else 'ФЕЙЛ'}  {name}")

    print()
    if failed:
        print(f"провалено {len(failed)} из {len(checks)}")
        return 1
    print(f"все проверки пройдены ({len(checks)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
