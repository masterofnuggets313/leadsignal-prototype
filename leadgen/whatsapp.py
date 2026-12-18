"""WhatsApp как канал ЛПР: проверка мобильного номера через веб-клиент.

Зачем отдельный слой, а не ещё один вызов в пайплайне. У WhatsApp нет
открытого API «есть ли такой номер», поэтому проверка идёт через веб-версию:
залогиненный профиль браузера на golubot открывает `send?phone=<номер>` и
смотрит, открылся чат или WhatsApp ответил «не зарегистрирован». Это долго
(секунды на номер), поэтому проверяем пачкой в конце прогона, а не по
карточке.

Кэш обязателен. Номер не меняется: если вчера он был в WhatsApp, сегодня
ответ тот же, а каждый заход — это живой браузер и риск для аккаунта.
Сроки как у Telegram: найден — 90 дней, не найден — 30 (номер могли завести
или владелец закрыл поиск по номеру).

Формат кэша — JSON рядом с данными, как `tg_phones`: `leadgen` не знает про
базу, и это разделение держит конвейер независимым от веба.
"""
from __future__ import annotations

import json
import logging
import os
import shlex
import subprocess
from datetime import date
from pathlib import Path

from . import phones

log = logging.getLogger(__name__)

BASE = Path(__file__).resolve().parent.parent
CACHE_PATH = Path(
    os.environ.get("WHATSAPP_CACHE") or (BASE / "data" / "cache" / "whatsapp.json")
)

TTL_FOUND_DAYS = 90
TTL_MISSING_DAYS = 30
KEEP_DAYS = 365

# Сколько номеров за один заход браузера. Меньше — браузер поднимается чаще,
# больше — одна проверка идёт минутами и держит процесс.
BATCH = 25


def remote_command() -> str:
    """Команда вызова проверки на машине с профилем WhatsApp. Пусто — выключено."""
    return (os.environ.get("WHATSAPP_REMOTE_CMD") or "").strip()


def available() -> tuple[bool, str]:
    if not remote_command():
        return False, "WHATSAPP_REMOTE_CMD не задан — проверка WhatsApp выключена"
    return True, "удалённый WhatsApp"


def _today() -> date:
    return date.today()


def _key(phone: str) -> str:
    return phones.normalize_any(phone) or phones.digits(phone)


def _load() -> dict:
    if not CACHE_PATH.exists():
        return {}
    try:
        data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: dict) -> None:
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CACHE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(CACHE_PATH)


def _parse(ts: str) -> date | None:
    try:
        return date.fromisoformat((ts or "")[:10])
    except ValueError:
        return None


def cached(number: str, today: date) -> tuple[bool, dict | None]:
    entry = _load().get(number)
    if not entry:
        return False, None
    when = _parse(entry.get("checked_at"))
    if not when:
        return False, None
    ttl = TTL_FOUND_DAYS if entry.get("exists") else TTL_MISSING_DAYS
    if (today - when).days > ttl:
        return False, None
    return True, {"exists": bool(entry.get("exists")), "title": entry.get("title") or ""}


def _remote_check(numbers: list[str], timeout: int = 900) -> dict[str, dict]:
    """Спросить golubot: открыть браузер и проверить номера пачкой."""
    cmd = remote_command()
    if not cmd:
        return {}
    try:
        proc = subprocess.run(
            shlex.split(cmd) + ["whatsapp-check", *numbers],
            capture_output=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("WhatsApp удалённо недоступен: %s", exc)
        return {}
    if proc.returncode != 0:
        log.warning(
            "проверка WhatsApp вернула код %s: %s",
            proc.returncode, proc.stderr.decode("utf-8", "ignore")[:200],
        )
        return {}
    try:
        data = json.loads(proc.stdout.decode("utf-8", "ignore") or "{}")
    except json.JSONDecodeError as exc:
        log.warning("ответ проверки WhatsApp не разобрать: %s", exc)
        return {}
    if isinstance(data, dict) and "error" in data:
        log.warning("проверка WhatsApp: %s", data["error"])
        return {}
    return {k: v for k, v in (data or {}).items() if isinstance(v, dict)}


def check(numbers: list[str], resolver=None, today: date | None = None) -> dict[str, dict]:
    """Проверить номера в WhatsApp с кэшем. {номер: {"exists": bool, "title": str}}."""
    today = today or _today()
    out: dict[str, dict] = {}
    todo: list[tuple[str, str]] = []
    seen: set[str] = set()

    for raw in numbers or []:
        number = _key(raw)
        if not number or number in seen:
            continue
        seen.add(number)
        known, info = cached(number, today)
        if known:
            out[raw] = info
            continue
        todo.append((raw, number))

    if not todo:
        return out

    resolver = resolver or _remote_check
    found: dict[str, dict] = {}
    for start in range(0, len(todo), BATCH):
        chunk = [number for _, number in todo[start:start + BATCH]]
        try:
            found.update(resolver(chunk) or {})
        except Exception as exc:  # noqa: BLE001 — добавка не должна ронять прогон
            log.warning("проверка WhatsApp не удалась: %s", exc)

    data = _load()
    now = today.isoformat()
    for raw, number in todo:
        info = found.get(number)
        if not isinstance(info, dict) or "exists" not in info:
            # Не ответили — не кэшируем: записать «нет» значит потерять номер.
            continue
        exists = bool(info.get("exists"))
        title = str(info.get("title") or "")
        data[number] = {"checked_at": now, "exists": exists, "title": title}
        out[raw] = {"exists": exists, "title": title}

    cutoff = today.toordinal() - KEEP_DAYS
    data = {
        k: v for k, v in data.items()
        if (w := _parse((v or {}).get("checked_at"))) is None or w.toordinal() >= cutoff
    }
    _save(data)
    return out


def whatsapp_channel(number: str, info: dict):
    """Канал WhatsApp для карточки человека."""
    from .models import Channel

    digits = phones.digits(number)
    return Channel(
        kind="whatsapp",
        value=digits,
        source_kind="whatsapp",
        source_url=f"https://wa.me/{digits}",
        is_valid=True,
        check_note="номер зарегистрирован в WhatsApp",
        guessed=False,
        strength=2,
    )


def enrich_resolutions(resolutions, resolver=None, today: date | None = None) -> int:
    """Добавить WhatsApp-канал людям с мобильным номером (для prepared-списка)."""
    targets: list[tuple[object, list[str]]] = []
    for resolution in resolutions or []:
        person = getattr(resolution, "person", None)
        if person is None:
            continue
        if any(ch.kind == "whatsapp" for ch in (person.channels or [])):
            continue
        numbers: list[str] = []
        for channel in person.channels or []:
            if channel.kind != "phone" or getattr(channel, "guessed", False):
                continue
            value = phones.normalize_any(channel.value or "")
            if value and phones.is_mobile(value) and value not in numbers:
                numbers.append(value)
        if numbers:
            targets.append((resolution, numbers))
    if not targets:
        return 0

    all_numbers = [n for _, items in targets for n in items]
    found = check(all_numbers, resolver=resolver, today=today)
    added = 0
    for resolution, items in targets:
        for number in items:
            info = found.get(number)
            if not info or not info.get("exists"):
                continue
            channel = whatsapp_channel(number, info)
            resolution.person.channels.append(channel)
            if hasattr(resolution, "channels"):
                resolution.channels.append(channel)
            added += 1
            break
    return added
