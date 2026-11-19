"""Телефоны с сайта компании — вход в поиск Telegram по номеру.

Поиск по ФИО в Telegram ненадёжен: однофамильцев много, а работодателя в био
пишут редко. Номер телефона — уникальный ключ, и `contacts.resolvePhone`
отвечает по нему однозначно: либо аккаунт, либо «такого нет».

Источник номеров — сайт компании. Это единственное место, где номер
опубликован намеренно и для связи: городской в подвале, мобильный менеджера
в карточке сотрудника. Придумывать номера нельзя — они не восстанавливаются.
"""
from __future__ import annotations

import re

# Мобильные РФ/КЗ — 79x и 77x, Беларусь — 375. Всё остальное (7800, 7495,
# 7499 и прочие городские) в Telegram не встречается: аккаунт привязан к
# мобильному. Фильтр по префиксу убирает шум до запроса к Telegram.
_MOBILE_PREFIXES = ("79", "77", "375")

_PHONE_RE = re.compile(
    r"(?:\+7|8)[\s\-\(]*(?:\(\d{3}\)|\d{3})[\s\-\)]*\d{3}[\s\-]?\d{2}[\s\-]?\d{2}"
)
_BY_RE = re.compile(r"\+375[\s\-\(]*\d{2}[\s\-\)]*\d{3}[\s\-]?\d{2}[\s\-]?\d{2}")

# Для карточки контакта годится любой номер: городской в подвале — это рабочая
# точка входа, просто в Telegram по нему не пробиться. Поэтому два набора
# функций: `extract` (мобильные, вход в userbot) и `extract_any` (все номера).
_ANY_RE = re.compile(
    r"(?:\+7|8)[\s\-\(]*\(?\d{3}\)?[\s\-\)]*\d{3}[\s\-]?\d{2}[\s\-]?\d{2}"
)


def normalize(raw: str) -> str:
    """Привести номер к цифрам без плюса. Пустая строка — не мобильный."""
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 11 and digits[0] in "78":
        num = "7" + digits[1:]
    elif len(digits) == 10 and digits[0] == "9":
        num = "7" + digits
    elif len(digits) == 12 and digits.startswith("375"):
        num = digits
    else:
        return ""
    return num if num.startswith(_MOBILE_PREFIXES) else ""


def extract(text: str, tel_links: list[str] | None = None) -> list[str]:
    """Все мобильные номера со страницы, без дублей.

    `tel:`-ссылки идут первыми: там номер записан машинно и не искажается
    вёрсткой. Текст — второй заход, для номеров, набранных в абзаце.
    """
    out: list[str] = []
    candidates = list(tel_links or [])
    candidates += _PHONE_RE.findall(text or "")
    candidates += _BY_RE.findall(text or "")
    for raw in candidates:
        num = normalize(raw)
        if num and num not in out:
            out.append(num)
    return out


def pretty(num: str) -> str:
    """Человеческий вид для интерфейса: +7 999 123-45-67."""
    if num.startswith("7") and len(num) == 11:
        return f"+7 {num[1:4]} {num[4:7]}-{num[7:9]}-{num[9:11]}"
    return f"+{num}"


def normalize_any(raw: str) -> str:
    """Любой номер к виду `7XXXXXXXXXX`. Не мобильный — тоже номер.

    Отличие от `normalize`: там фильтр по префиксу, потому что `+7 495 ...`
    в Telegram не встречается и запрос к userbot'у был бы потрачен зря.
    Здесь наоборот: городской номер — это рабочий телефон компании, и в
    карточке он нужен. Смешивать нельзя, поэтому две функции.
    """
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 11 and digits[0] in "78":
        return "7" + digits[1:]
    if len(digits) == 10:
        return "7" + digits
    if len(digits) == 12 and digits.startswith("375"):
        return digits
    return ""


def extract_any(text: str, tel_links: list[str] | None = None) -> list[str]:
    """Все телефоны со страницы, включая городские и 8-800, без дублей."""
    out: list[str] = []
    candidates = list(tel_links or [])
    candidates += _ANY_RE.findall(text or "")
    candidates += _BY_RE.findall(text or "")
    for raw in candidates:
        num = normalize_any(raw)
        if num and num not in out:
            out.append(num)
    return out


def is_mobile(num: str) -> bool:
    """Мобильный ли номер: только по таким Telegram отвечает профилем."""
    return bool(normalize(num))


def kind_label(num: str) -> str:
    """Подпись для карточки: читателю важно, мобильный это или общий."""
    if is_mobile(num):
        return "мобильный"
    if num.startswith("7800"):
        return "8-800"
    return "городской"

