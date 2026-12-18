"""Счётчик обращений к Telegram: защита личного аккаунта от бана.

Лимиты Telegram не публикует, поэтому берутся заведомо низкие: лучше
недобрать контактов, чем потерять аккаунт. Счётчик живёт в файле, а не в
памяти процесса, потому что обращаться к Telegram могут сразу несколько
путей: пайплайн, веб-приложение, ручной запуск. Общий счётчик — единственный
способ увидеть настоящий дневной расход.

Три вида обращений считаются раздельно, у каждого свой вес:

  search          — `contacts.Search`, поиск по ФИО. Самый дорогой: именно
                    на нём Telegram начинает отвечать FloodWait.
  resolve_phone   — `contacts.resolvePhone`, точный и дешёвый.
  resolve_handle  — `get_entity`, проверка существования канала.

`FloodWait` не игнорируется: сервер сам называет паузу, и она записывается
как блокировка до времени. После блокировки дневной лимит снижается вдвое —
это признак, что темп всё ещё велик.
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import date, datetime
from pathlib import Path

log = logging.getLogger(__name__)

BASE = Path(__file__).resolve().parent.parent
STATE_PATH = Path(os.environ.get("TELEGRAM_THROTTLE_STATE") or (BASE / "tg_throttle.json"))

# Консервативно. Один аккаунт, живые люди тоже пользуются — оставляем запас.
#
# `resolve_phone` — 20 в сутки с паузой 5 секунд. Официально Telegram просит
# не чаще одного вызова в 3 секунды, но это технический минимум, а не
# безопасный темп: у продавцов таких чекеров суточный потолок на аккаунт
# 15-20, и при его превышении Telegram начинает отвечать «номера нет» на
# живые номера. То есть цена спешки — не ошибка, а тихая потеря контактов.
# Значение переопределяется из config.yaml (раздел `telegram`).
LIMITS = {
    "search": {"per_day": 100, "min_gap": 4.0},
    "resolve_phone": {"per_day": 20, "min_gap": 5.0},
    "resolve_handle": {"per_day": 200, "min_gap": 1.5},
}


def configure(limits: dict | None) -> None:
    """Переопределить лимиты из конфига. Неизвестные ключи игнорируются.

    Нужно, чтобы «не бомбить аккаунт» было настройкой, а не правкой модуля.
    Вызывается один раз при сборке пайплайна; тесты, которые меняют LIMITS
    напрямую, это не ломает.
    """
    if not limits:
        return
    for kind, values in limits.items():
        if kind not in LIMITS or not isinstance(values, dict):
            continue
        merged = dict(LIMITS[kind])
        for key in ("per_day", "min_gap"):
            if key in values:
                merged[key] = type(LIMITS[kind][key])(values[key])
        LIMITS[kind] = merged


def _today() -> str:
    """Дата в часовом поясе владельца аккаунта, а не машины.

    Сервер обычно живет в UTC, и тогда «новый день» наступает в 03:00 или
    позже по Москве. Для человека это выглядит как сломанный счетчик: он ждет
    сброса в полночь, а поиск продолжает отказывать. Пояс задается
    `TELEGRAM_THROTTLE_TZ`, по умолчанию Москва.
    """
    name = os.environ.get("TELEGRAM_THROTTLE_TZ") or "Europe/Moscow"
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo(name)).date().isoformat()
    except Exception:  # noqa: BLE001 — нет базы поясов, берем дату машины
        return date.today().isoformat()


def _empty() -> dict:
    # Дата обязательна с самого начала. С пустой датой каждое чтение считало
    # состояние «за прошлый день» и обнуляло счётчики — то есть счётчик,
    # который должен защищать аккаунт, не считал ничего.
    return {
        "date": _today(),
        "counts": {},
        "last": {},
        "blocked_until": 0.0,
        "floods": 0,
    }


def _load() -> dict:
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _empty()
    today = _today()
    if data.get("date") != today:
        # Новый день — счётчики обнуляются, блокировка и история флудов нет:
        # они не про сутки, а про аккаунт.
        data = {
            "date": today,
            "counts": {},
            "last": {},
            "blocked_until": data.get("blocked_until", 0.0),
            "floods": data.get("floods", 0),
        }
    return data


def _save(data: dict) -> None:
    tmp = STATE_PATH.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, STATE_PATH)
    except OSError as exc:
        log.warning("не удалось сохранить счётчик Telegram: %s", exc)


def check(kind: str) -> tuple[bool, float]:
    """Можно ли сделать ещё один запрос. Возвращает (можно, сколько ждать)."""
    limit = LIMITS.get(kind)
    if not limit:
        return True, 0.0

    data = _load()
    now = time.time()

    blocked_until = float(data.get("blocked_until") or 0)
    if blocked_until > now:
        return False, blocked_until - now

    per_day = limit["per_day"]
    if data.get("floods", 0) > 0:
        # После любого FloodWait темп режется вдвое до конца дня.
        per_day = max(10, per_day // 2)

    used = int((data.get("counts") or {}).get(kind, 0))
    if used >= per_day:
        return False, 0.0

    last = float((data.get("last") or {}).get(kind, 0))
    gap = limit["min_gap"]
    if last:
        elapsed = now - last
        if elapsed < gap:
            return True, gap - elapsed

    return True, 0.0


def note(kind: str) -> None:
    """Записать израсходованный запрос."""
    data = _load()
    counts = data.setdefault("counts", {})
    counts[kind] = int(counts.get(kind, 0)) + 1
    data.setdefault("last", {})[kind] = time.time()
    _save(data)


def note_flood(seconds: int) -> None:
    """Telegram назвал паузу — записать и больше не дёргать до её конца."""
    data = _load()
    until = time.time() + max(int(seconds), 1)
    data["blocked_until"] = max(float(data.get("blocked_until") or 0), until)
    data["floods"] = int(data.get("floods", 0)) + 1
    _save(data)
    log.warning("Telegram просит паузу %s с — поиск приостановлен", seconds)


def stats() -> dict:
    """Что потрачено за сутки — для интерфейса и диагностики."""
    data = _load()
    now = time.time()
    blocked = max(0.0, float(data.get("blocked_until") or 0) - now)
    return {
        "date": data.get("date"),
        "counts": dict(data.get("counts") or {}),
        "limits": {k: v["per_day"] for k, v in LIMITS.items()},
        "blocked_for": round(blocked),
        "floods": int(data.get("floods", 0)),
    }
