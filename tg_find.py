#!/usr/bin/env python3
"""Пакетный поиск людей в Telegram. Читает JSON со stdin, пишет JSON в stdout.

Зачем отдельный скрипт: hh.ru отдаёт 451 с зарубежного IP, а Telegram
недоступен с российского. Поэтому сбор сигналов и userbot живут на разных
машинах, и вызывающая сторона ходит сюда через ssh. Пакет на компанию, а не
на человека — иначе на каждый запрос тратится отдельное SSH-соединение.

    echo '[{"name":"Шуляк Сергей Александрович","company":"DSM Group","domain":"dsm.ru"}]' \\
      | ssh telegram-host '/path/to/.venv/bin/python /path/to/tg_find.py'

Ответ: {"Шуляк Сергей Александрович": [{"username": ..., "level": ...}, ...]}
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

from leadgen import telegram_userbot  # noqa: E402

# Лимиты Telegram живут рядом с сессией, а не в конфиге приложения: считать
# запросы должен тот, кто их делает. Файл необязателен — без него остаются
# встроенные, осторожные значения.
_LIMITS_PATH = Path(__file__).resolve().parent / "tg_limits.json"
if _LIMITS_PATH.exists():
    try:
        from leadgen import tg_throttle

        tg_throttle.configure(json.loads(_LIMITS_PATH.read_text(encoding="utf-8")))
    except Exception:  # noqa: BLE001 — битый файл не должен ронять поиск
        pass


def main() -> int:
    raw = sys.stdin.read().strip()
    if not raw:
        json.dump({}, sys.stdout, ensure_ascii=False)
        return 0
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        json.dump({"error": f"плохой JSON: {exc}"}, sys.stdout, ensure_ascii=False)
        return 1

    ready, reason = telegram_userbot.available()
    if not ready:
        json.dump({"error": reason}, sys.stdout, ensure_ascii=False)
        return 1

    # Режим проверки хендлов: с российской машины t.me недоступен, поэтому
    # существование канала компании проверяется здесь.
    if "--resolve" in sys.argv:
        handles = payload.get("handles") or []
        out_handles: dict[str, dict | None] = {}
        for handle in handles:
            try:
                out_handles[handle] = telegram_userbot.resolve(handle)
            except Exception:  # noqa: BLE001
                out_handles[handle] = None
        json.dump(out_handles, sys.stdout, ensure_ascii=False)
        return 0

    # Режим поиска по номеру: телефон уникален, поэтому это самый точный
    # способ найти человека — если номер вообще известен.
    if "--resolve-phones" in sys.argv:
        numbers = payload.get("phones") or []
        try:
            found = telegram_userbot.resolve_phones(numbers)
        except Exception as exc:  # noqa: BLE001
            json.dump({"error": f"{type(exc).__name__}: {exc}"}, sys.stdout, ensure_ascii=False)
            return 1
        json.dump(found, sys.stdout, ensure_ascii=False)
        return 0

    # Лимит проверяется здесь, рядом с сессией: счетчик лежит на этой машине.
    # Иначе вызывающая сторона получает пустой список и решает, что людей нет,
    # хотя поиск даже не начинался.
    from leadgen import tg_throttle

    allowed, wait = tg_throttle.check("search")
    if not allowed:
        json.dump({"__throttled__": [{"wait": wait}]}, sys.stdout, ensure_ascii=False)
        return 0

    items = payload if isinstance(payload, list) else []
    out: dict[str, list[dict]] = {}
    for item in items:
        name = (item.get("name") or "").strip()
        if not name:
            continue
        try:
            out[name] = telegram_userbot.find_candidates(
                name, item.get("company") or "", item.get("domain") or ""
            )
        except Exception as exc:  # noqa: BLE001 — один сбой не должен рушить пакет
            out[name] = [{"error": f"{type(exc).__name__}: {exc}"}]

    json.dump(out, sys.stdout, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
