"""Статус контакта и срок его жизни.

Статус НЕ хранится в базе отдельным полем. Он выводится из трёх фактов,
которые уже есть: `strength` (результат проверки, 0/1/2), `guessed`
(догадка по шаблону) и тип канала. Отдельная колонка `status` означала бы
третье место, где одно и то же утверждение может разойтись с правдой —
а расходиться оно начнёт в первый же день, когда проверка обновится, а
статус забудут переписать.

Срок жизни (`TTL_DAYS`) — замена константе `recency = 0.8` в arbiter.py.
Константа врала одинаково для всех каналов; на самом деле телеграм-хендл,
опубликованный компанией, живёт год, а гипотеза `имя.фамилия@` устаревает
за месяц, потому что человек уходит, а шаблон остаётся.

Функции принимают и dataclass `Channel`, и `sqlite3.Row`/dict: в карточке
каналы приходят из базы строками, и заводить ради этого второй набор правил
означало бы получить два разных статуса у одного контакта.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

# Сколько дней контакт считается свежим. Ключ — source_kind (или "guessed").
TTL_DAYS: dict[str, int] = {
    "website": 365,        # опубликовано самой компанией — живёт долго
    "egrul": 365,          # выписка меняется медленно
    "userbot": 180,        # аккаунт могли удалить
    "dadata": 365,
    "provider": 180,       # платный провайдер: данные стареют, но не мгновенно
    "phone": 180,
    "tender": 180,         # контакт из извещения: живет, пока идет закупка
    "companium": 180,      # карточка компании: номер меняется вместе с офисом
    "vk_api": 180,         # профиль из поиска VK: место работы меняется
    "guessed": 30,         # шаблон имя.фамилия@ — самый скоропортящийся
    "email_pattern": 30,
}
DEFAULT_TTL = 180

STATUSES = ("verified", "probable", "unverified", "rejected")

STATUS_LABELS = {
    "verified": "подтверждён",
    "probable": "вероятно",
    "unverified": "не проверен",
    "rejected": "отклонён",
}

FRESHNESS_LABELS = {
    "fresh": "актуален",
    "stale": "устарел",
    "unknown": "дата не задана",
}

OWNERSHIP_LABELS = {
    "confirmed": "подтверждён",
    "unconfirmed": "не подтверждён",
    "unknown": "неизвестно",
    "conflict": "противоречие",
}

LINK_STATUS_LABELS = {
    "active": "активна",
    "stale": "устарела",
    "conflict": "противоречие",
}

# Формулировки, которыми verify.py сообщает «этого точно нет». Отличать их от
# «не смог проверить» обязательно: первое — факт, второе — отсутствие факта.
_NEGATIVE_MARKERS = (
    "ящика нет",
    "профиля нет",
    "аккаунта нет",
    "не найден",
    "не существует",
    "некорректный синтаксис",
    "битая",
    "404",
    "домен не принимает почту",
)


def _get(obj, name: str, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)
    try:
        return obj[name]
    except (IndexError, KeyError, TypeError):
        return getattr(obj, name, default)


def _parse(value: str) -> date | None:
    if not value:
        return None
    text = str(value).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text[: len(fmt) + 2].strip(), fmt).date()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        return None


def today() -> date:
    return date.today()


def days_since(stamp: str) -> int | None:
    """Сколько дней прошло с даты в строке. None — даты нет."""
    when = _parse(stamp)
    if when is None:
        return None
    return max(0, (today() - when).days)


def age_days(channel) -> int | None:
    """Возраст по последней проверке, иначе по находке. None — дат нет."""
    stamp = _get(channel, "last_checked_at", "") or _get(channel, "found_at", "")
    return days_since(stamp)


def ttl_days(channel) -> int:
    if _get(channel, "guessed", False):
        return TTL_DAYS["guessed"]
    kind = _get(channel, "source_kind", "") or ""
    if kind in TTL_DAYS:
        return TTL_DAYS[kind]
    channel_kind = _get(channel, "kind", "") or ""
    return TTL_DAYS.get(channel_kind, DEFAULT_TTL)


def is_stale(channel) -> bool:
    """Истёк ли срок. Нет дат — не считаем просроченным, но и не хвалим."""
    age = age_days(channel)
    return age is not None and age > ttl_days(channel)


def freshness_status(channel) -> str:
    """Независимый статус актуальности: fresh / stale / unknown."""
    age = age_days(channel)
    if age is None:
        return "unknown"
    return "stale" if age > ttl_days(channel) else "fresh"


def _negative(note: str) -> bool:
    low = (note or "").lower()
    return any(marker in low for marker in _NEGATIVE_MARKERS)


def status(channel, level: str = "person") -> str:
    """Один из STATUSES. `level` — "person" или "company".

    Разница принципиальная: корпоративный номер на странице контактов
    подтверждён самим фактом публикации, а личный номер, стоящий рядом с ФИО,
    не подтверждён ничем, пока по нему не ответил именно этот человек.
    """
    note = _get(channel, "check_note", "") or ""
    strength = int(_get(channel, "strength", 0) or 0)
    guessed = bool(_get(channel, "guessed", False))
    kind = _get(channel, "kind", "") or ""

    if _negative(note) and strength == 0:
        return "rejected"

    if kind == "phone":
        # Позвонить в рамках сбора нельзя, значит «подтверждён» недостижим.
        if level == "company":
            return "verified" if strength >= 2 else "probable"
        return "probable" if strength >= 1 else "unverified"

    if guessed:
        # MX домена отвечает «ящик может существовать» — это не про человека.
        return "probable" if strength >= 1 else "unverified"

    if strength >= 2:
        return "probable" if is_stale(channel) else "verified"
    if strength >= 1:
        return "probable"
    return "unverified"


def explain(channel, level: str = "person") -> str:
    """Короткая фраза для карточки: почему такой статус.

    Задача не украсить, а снять главный вопрос клиента — «это реальный
    контакт или догадка». Поэтому у догадки причина называется прямо.
    """
    note = (_get(channel, "check_note", "") or "").strip()
    guessed = bool(_get(channel, "guessed", False))
    kind = _get(channel, "kind", "") or ""
    current = status(channel, level)

    if current == "rejected":
        return note or "проверка не нашла подтверждения"

    if guessed:
        base = "собран по корпоративному шаблону, на сайте не публиковался"
        return f"{base}; {note}" if note else base

    if kind == "phone":
        if level == "company":
            return "номер опубликован компанией на странице контактов"
        return "номер указан рядом с ФИО; принадлежность человеку не подтверждена"

    if is_stale(channel):
        age = age_days(channel)
        return f"проверено {age} дн. назад, срок истёк — нужно перепроверить"

    if note:
        return note

    if current == "unverified":
        return "значение найдено, но проверка не запускалась"
    return "найдено на странице компании"


def summarize(channels, level: str = "person") -> dict[str, int]:
    """Счётчики по статусам — для блока `summary` в ответе модуля."""
    out = {name: 0 for name in STATUSES}
    for channel in channels:
        out[status(channel, level)] += 1
    return out


def stale_after(channel) -> str:
    """Дата, после которой контакт перестаёт быть свежим."""
    stamp = _get(channel, "last_checked_at", "") or _get(channel, "found_at", "")
    when = _parse(stamp)
    if when is None:
        return ""
    return (when + timedelta(days=ttl_days(channel))).isoformat()
