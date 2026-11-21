"""Проверки счётчика обращений к Telegram.

Счётчик — защита личного аккаунта, поэтому проверяется как защита, а не как
утилита: он обязан накапливать расход между вызовами и обязан останавливать
работу, когда лимит выбран.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from leadgen import tg_throttle  # noqa: E402


def main() -> int:
    checks: list[tuple[str, bool]] = []

    with tempfile.TemporaryDirectory() as tmp:
        tg_throttle.STATE_PATH = Path(tmp) / "throttle.json"

        print("[накопление]")
        tg_throttle.note("search")
        tg_throttle.note("search")
        tg_throttle.note("search")
        stats = tg_throttle.stats()
        checks.append(("три запроса учтены", stats["counts"].get("search") == 3))

        # Главный регресс: раньше дата не инициализировалась, и каждое чтение
        # считало состояние «за прошлый день», обнуляя счётчики.
        saved = json.loads(Path(tg_throttle.STATE_PATH).read_text(encoding="utf-8"))
        checks.append(("дата записана", bool(saved.get("date"))))

        print("\n[лимит]")
        tg_throttle.LIMITS["search"] = {"per_day": 4, "min_gap": 0}
        allowed, wait = tg_throttle.check("search")
        checks.append(("после трёх из четырёх — можно", allowed))
        tg_throttle.note("search")
        allowed, _ = tg_throttle.check("search")
        checks.append(("лимит выбран — нельзя", not allowed))

        print("\n[пауза между запросами]")
        tg_throttle.LIMITS["resolve_phone"] = {"per_day": 100, "min_gap": 5.0}
        tg_throttle.note("resolve_phone")
        allowed, wait = tg_throttle.check("resolve_phone")
        checks.append(("можно, но с паузой", allowed and wait > 0))
        checks.append(("пауза не больше интервала", wait <= 5.0))

        print("\n[FloodWait]")
        tg_throttle.note_flood(30)
        allowed, wait = tg_throttle.check("resolve_phone")
        checks.append(("после флуда — нельзя", not allowed))
        checks.append(("ждём названное время", wait > 20))
        checks.append(("флуд посчитан", tg_throttle.stats()["floods"] == 1))

        print("\n[новый день]")
        data = json.loads(Path(tg_throttle.STATE_PATH).read_text(encoding="utf-8"))
        data["date"] = "2020-01-01"
        data["blocked_until"] = 0.0
        Path(tg_throttle.STATE_PATH).write_text(json.dumps(data), encoding="utf-8")
        stats = tg_throttle.stats()
        checks.append(("счётчики обнулились", stats["counts"].get("search") in (None, 0)))
        checks.append(("флуды помнятся", stats["floods"] == 1))

        print("\n[после флуда лимит ниже]")
        tg_throttle.LIMITS["search"] = {"per_day": 100, "min_gap": 0}
        data = json.loads(Path(tg_throttle.STATE_PATH).read_text(encoding="utf-8"))
        # Дату вернуть на сегодня: иначе счётчик законно обнулится как «новый день».
        # Берется дата модуля, а не машины: пояс владельца может отличаться от
        # пояса сервера, и тогда тест проверял бы не то, что делает код.
        data["date"] = tg_throttle._today()
        data["counts"] = {"search": 60}
        data["last"] = {}
        Path(tg_throttle.STATE_PATH).write_text(json.dumps(data), encoding="utf-8")
        allowed, _ = tg_throttle.check("search")
        # 100 в сутки, но после флуда — 50; 60 уже израсходовано.
        checks.append(("урезанный лимит остановил", not allowed))

        print("\n[пояс владельца]")
        from datetime import datetime, timezone
        import os

        os.environ["TELEGRAM_THROTTLE_TZ"] = "UTC"
        checks.append((
            "дата берется по поясу из переменной",
            tg_throttle._today() == datetime.now(timezone.utc).date().isoformat(),
        ))
        os.environ.pop("TELEGRAM_THROTTLE_TZ", None)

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
