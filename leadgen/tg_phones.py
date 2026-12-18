"""Кэш проверок номера в Telegram: один номер — одна проверка.

Зачем отдельный слой. `contacts.resolvePhone` — единственный запрос, который
тратит доверие к аккаунту: за серию обращений Telegram отвечает FloodWait, а
потом и ограничением. При этом номер не меняется: если вчера по нему нашелся
аккаунт `@ivan`, сегодня ответ будет тот же. Значит повторная проверка — это
потраченный впустую ресурс, которого у нас один аккаунт.

Сроки разные для двух ответов, и это не формальность:

  найден   90 дней. Username человек меняет редко, аккаунт живёт годами.
  не найден 30 дней. Аккаунт могли завести, а могли просто закрыть поиск по
           номеру — второй случай не изменится никогда, первый может.

Отдельно хранится «не проверяли». Это не то же самое, что «не нашли»:
проверка могла прерваться на лимите, и записать такой номер как пустой
значило бы навсегда похоронить живого человека. Поэтому в кэш попадает
только то, на что Telegram ответил.

Формат файла — как у `tg_throttle`: JSON рядом с данными, атомарная запись.
Класть это в SQLite нельзя: `leadgen` не знает про базу, и это разделение
держит конвейер независимым от веба.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import date, datetime
from pathlib import Path

from . import phones

log = logging.getLogger(__name__)

BASE = Path(__file__).resolve().parent.parent
CACHE_PATH = Path(
    os.environ.get("TELEGRAM_PHONE_CACHE") or (BASE / "data" / "cache" / "tg_phones.json")
)

TTL_FOUND_DAYS = 90
TTL_MISSING_DAYS = 30
# Дольше этого не храним вовсе: файл не должен расти бесконечно.
KEEP_DAYS = 365


def _today() -> date:
    return date.today()


def _key(phone: str) -> str:
    """Ключ кэша: номер в каноническом виде.

    `digits` мало: `8 903 ...` и `+7 903 ...` дают разные строки цифр, и один
    человек занимал бы в кэше две записи, а лимит тратился дважды.
    `normalize_any` приводит ведущую восьмёрку к семёрке.
    """
    return phones.normalize_any(phone) or phones.digits(phone)


def _parse(value: str) -> date | None:
    try:
        return datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _load() -> dict:
    try:
        data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(data: dict) -> None:
    try:
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, CACHE_PATH)
    except OSError as exc:
        log.warning("не удалось сохранить кэш номеров: %s", exc)


def _ttl(entry: dict) -> int:
    return TTL_FOUND_DAYS if entry.get("info") else TTL_MISSING_DAYS


def _fresh(entry: dict, today: date) -> bool:
    when = _parse(entry.get("checked_at"))
    if when is None:
        return False
    return (today - when).days <= _ttl(entry)


def cached(phone: str, today: date | None = None) -> tuple[bool, dict | None]:
    """Что известно про номер: (знаем ли, аккаунт или None)."""
    number = _key(phone)
    if not number:
        return False, None
    entry = _load().get(number)
    if not isinstance(entry, dict) or not _fresh(entry, today or _today()):
        return False, None
    return True, entry.get("info")


def remember(phone: str, info: dict | None, today: date | None = None) -> None:
    """Записать ответ Telegram. `None` значит «проверяли, аккаунта нет»."""
    number = _key(phone)
    if not number:
        return
    data = _load()
    data[number] = {"checked_at": (today or _today()).isoformat(), "info": info or None}
    # Чистим по настоящей дате, а не по дате проверки: иначе запись с давним
    # `checked_at` сама себя считает свежей и не вычищается никогда.
    cutoff = _today().toordinal() - KEEP_DAYS
    data = {
        key: entry
        for key, entry in data.items()
        if (when := _parse((entry or {}).get("checked_at"))) is None
        or when.toordinal() >= cutoff
    }
    _save(data)


def resolve(
    numbers: list[str],
    resolver=None,
    today: date | None = None,
) -> dict[str, dict | None]:
    """Проверить номера, пропустив те, что уже известны.

    `resolver` — функция вида `list[str] -> dict[str, dict | None]`. По
    умолчанию берётся `telegram_userbot.resolve_phones`; в тестах подменяется,
    потому что тест не должен ходить в сеть.

    Возвращает словарь по исходным записям номеров, чтобы вызывающий код не
    думал про нормализацию. Номера, которые не удалось проверить (лимит,
    обрыв), в результат не попадают и в кэш не пишутся.
    """
    today = today or _today()
    out: dict[str, dict | None] = {}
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

    if resolver is None:
        from . import telegram_userbot

        resolver = telegram_userbot.resolve_phones

    try:
        found = resolver([number for _, number in todo]) or {}
    except Exception as exc:  # noqa: BLE001 — кэш важнее, но падать нельзя
        log.warning("проверка номеров не удалась: %s", exc)
        return out

    for raw, number in todo:
        # Ключа нет — номер не проверяли (лимит или обрыв). Не кэшируем:
        # записать его как «аккаунта нет» значит потерять человека навсегда.
        if number not in found:
            continue
        info = found[number]
        remember(number, info, today)
        out[raw] = info

    return out


def stats() -> dict:
    """Что в кэше — для диагностики и интерфейса."""
    data = _load()
    found = sum(1 for entry in data.values() if (entry or {}).get("info"))
    return {
        "phones": len(data),
        "found": found,
        "missing": len(data) - found,
        "path": str(CACHE_PATH),
    }


def telegram_channel(number: str, info: dict):
    """Канал Telegram из ответа `resolvePhone`. Один конструктор на все пути.

    Раньше канал собирался только в пайплайне, и второй путь (закупки) его не
    получал вовсе. Два места сборки одного и того же означали бы два разных
    `check_note` у одного контакта — и разное доверие к нему на экране.
    """
    from .models import Channel

    username = (info or {}).get("username") or ""
    title = (info or {}).get("title") or "без имени"
    if username:
        note = f"телефон, аккаунт Telegram: {title}"
    else:
        note = f"телефон, аккаунт есть ({title}), username нет — писать по номеру"
    return Channel(
        kind="telegram",
        value=username or f"+{number}",
        source_kind="phone",
        source_url=f"https://t.me/{username}" if username else f"https://t.me/+{number}",
        source_value=f"+{number}",
        is_valid=True,
        check_note=note,
        guessed=False,
        strength=2,
    )


def _mobiles(resolution) -> list[str]:
    """Мобильные номера человека, которые имеет смысл проверять.

    Городские не берём: в Telegram их нет по определению, а каждый запрос
    тратит ресурс аккаунта. Гипотезы и отклонённые — тоже мимо.
    """
    person = getattr(resolution, "person", None)
    if person is None:
        return []
    out: list[str] = []
    for channel in person.channels or []:
        if channel.kind != "phone" or channel.guessed:
            continue
        if getattr(channel, "is_valid", True) is False:
            continue
        value = phones.normalize(channel.value or "")
        if value and value not in out:
            out.append(value)
    return out


def enrich(resolutions: list, resolver=None, today: date | None = None) -> int:
    """Добрать Telegram по мобильным номерам пачкой. Возвращает число находок.

    Пачкой, а не по одному: `resolvePhone` требует подключения к Telegram, и
    тридцать отдельных подключений подряд — это ровно то поведение, за которое
    аккаунт получает ограничение. Один заход на весь прогон.

    Канал кладётся и в `person.channels`, и в `resolution.channels`: сохраняет
    карточку `store.add_person`, который читает именно `person.channels`, а
    выгрузка и карточка лида читают `resolution.channels`. Раньше это были
    два разных списка, и правка одного не доезжала до второго.
    """
    targets: list[tuple[object, list[str]]] = []
    for resolution in resolutions or []:
        person = getattr(resolution, "person", None)
        if person is None:
            continue
        # Уже есть телеграм — второй не нужен, а запрос стоит квоты.
        if any(channel.kind == "telegram" for channel in (person.channels or [])):
            continue
        numbers = _mobiles(resolution)
        if numbers:
            targets.append((resolution, numbers))

    if not targets:
        return 0

    numbers = [number for _, items in targets for number in items]
    found = resolve(numbers, resolver=resolver, today=today)
    added = 0
    for resolution, items in targets:
        for number in items:
            info = found.get(number)
            if not info:
                continue
            channel = telegram_channel(number, info)
            resolution.person.channels.append(channel)
            resolution.channels.append(channel)
            added += 1
            break
    return added
