"""Верификация каналов: MX/SMTP для почты, публичный профиль для Telegram.

Шкала силы канала: 0 — невалиден, 1 — частичное подтверждение, 2 — подтверждён.
MX без SMTP — это единица, а не двойка: домен принимает почту, но ящик может не существовать.
"""
from __future__ import annotations

import logging
import re
import smtplib

import dns.resolver
import requests

log = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 LeadgenPrototype/0.1"
)

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$", re.IGNORECASE)
_PROBE_SENDER = "noreply@example.org"

# Соцсети: проверяются точным ответом профиля (см. leadgen/social.py).
SOCIAL_KINDS = {"github", "vk", "habr", "tenchat", "linkedin", "x", "ok", "dzen"}


_MX_CACHE: dict[str, tuple[list[tuple[int, str]], str]] = {}


def _mx_hosts(domain: str, timeout: int) -> tuple[list[tuple[int, str]], str]:
    """MX кэшируется: у всех паттернов одного человека домен общий."""
    if domain in _MX_CACHE:
        return _MX_CACHE[domain]
    try:
        answers = dns.resolver.resolve(domain, "MX", lifetime=timeout)
        hosts = sorted((r.preference, str(r.exchange).rstrip(".")) for r in answers)
        result = (hosts, "" if hosts else "нет MX-записей")
    except dns.resolver.NXDOMAIN:
        result = ([], "домен не существует")
    except dns.resolver.NoAnswer:
        result = ([], "нет MX-записей")
    except Exception as exc:  # noqa: BLE001 — сеть/DNS бывают любыми
        result = ([], f"DNS недоступен: {type(exc).__name__}")
    _MX_CACHE[domain] = result
    return result


def check_email(email: str, want_smtp: bool = False, timeout: int = 6,
                use_dadata: bool = False) -> tuple[int, str]:
    if not _EMAIL_RE.match(email or ""):
        return 0, "некорректный синтаксис"
    # Платная проверка DaData идёт первой: она отвечает про ящик, а не про
    # домен. Если тариф её не умеет (`None`), честно откатываемся на MX.
    if use_dadata:
        from . import dadata

        verdict = dadata.check_email(email, timeout=max(timeout, 10))
        if verdict is not None:
            return verdict
    domain = email.split("@", 1)[1].lower()

    hosts, error = _mx_hosts(domain, timeout)
    if error:
        return 0, error

    if not want_smtp:
        return 1, f"MX есть ({hosts[0][1]}), ящик не проверялся"

    host = hosts[0][1]
    try:
        with smtplib.SMTP(host, 25, timeout=timeout) as server:
            server.helo("example.org")
            server.mail(_PROBE_SENDER)
            code, _message = server.rcpt(email)
        if code in (250, 251):
            return 2, "SMTP: ящик принят"
        if code in (550, 551, 553):
            return 0, f"SMTP: ящика нет (код {code})"
        return 1, f"SMTP: неоднозначный ответ ({code})"
    except Exception as exc:  # noqa: BLE001
        return 1, f"MX есть, SMTP недоступен: {type(exc).__name__}"


def check_telegram(username: str, timeout: int = 10) -> tuple[int, str]:
    """Проверка хендла вынесена в leadgen.telegram: там же честная семантика
    «404 в каталоге ≠ профиля нет» и запасная проверка, когда t.me недоступен.

    Если поднят userbot (Telethon с сессией), он отвечает точно — и «да», и «нет».
    """
    from . import telegram_userbot
    from .telegram import check_handle

    ready, _reason = telegram_userbot.available()
    if ready:
        info = telegram_userbot.resolve(username)
        if info:
            title = info.get("title") or ""
            note = f"профиль существует (userbot){': ' + title if title else ''}"
            return 2, note
        return 0, "профиля нет (userbot)"

    level, note, _title = check_handle(username, timeout=timeout)
    return level, note


def check_social(network: str, handle: str, timeout: int = 10) -> tuple[int, str, str]:
    """Тройка, как у check_handle: сила, пояснение, подпись профиля."""
    from . import social

    return social.check(network, handle, timeout=timeout)


def verify_person_channels(person, want_smtp: bool = False, delay: float = 0.4,
                           use_dadata: bool = False) -> None:
    """Проставляет is_valid/strength/check_note всем каналам человека."""
    import time

    seen: set[tuple[str, str]] = set()
    unique = []
    for channel in person.channels:
        key = (channel.kind, channel.value.lower())
        if key in seen:
            continue
        seen.add(key)
        unique.append(channel)
    person.channels = unique

    for channel in person.channels:
        # Канал, найденный самим userbot'ом, уже доказан: аккаунт отдал его
        # `contacts.Search`, а не парсер. Перепроверять его через t.me нельзя —
        # с российской машины этот домен недоступен, и проверка обнуляла силу
        # реально найденному контакту.
        if channel.source_kind == "userbot":
            channel.is_valid = channel.strength >= 1
            continue
        if channel.kind == "phone":
            # Номер нельзя проверить, не позвонив. Сила уже проставлена по
            # происхождению (2 — номер в блоке сотрудника, 1 — общий с сайта),
            # и перезаписывать её нулём «неизвестный тип канала» нельзя.
            #
            # Валидность при этом ставим: номер, опубликованный компанией или
            # стоящий рядом с ФИО, — рабочий канал. Без этого флага телефон
            # выпадал из `best_channel`, и карточка с единственным номером
            # выглядела как карточка без контактов.
            channel.is_valid = channel.strength >= 1
            continue
        if channel.kind == "email":
            # Паттерн проверяем только по MX: SMTP-хендшейк на догадке бессмысленен.
            level, note = check_email(
                channel.value,
                want_smtp=want_smtp and not channel.guessed,
                use_dadata=use_dadata,
            )
        elif channel.kind == "telegram":
            level, note = check_telegram(channel.value)
        elif channel.kind in SOCIAL_KINDS:
            level, note, _title = check_social(channel.kind, channel.value)
        else:
            level, note = 0, "неизвестный тип канала"

        channel.strength = level
        channel.is_valid = level >= 1
        # Примечание паттерна (шаблон домена и уверенность) уже стоит в канале.
        # Перезапись на «паттерн» теряла бы эту информацию, а она и есть
        # единственное, что отличает уверенную догадку от случайной.
        if channel.guessed:
            prefix = channel.check_note or "паттерн"
            channel.check_note = f"{prefix}; {note}"
        else:
            channel.check_note = note
        time.sleep(delay)
