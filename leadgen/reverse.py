"""Обратный поиск по исходным контактам из загруженной базы.

Зачем. Заказчик приносит выгрузку Контура с телефонами и почтами. Вопрос ТЗ:
чей это номер и кто за ним стоит.

- Телефон → аккаунт Telegram (userbot `resolve_phones`) → ФИО/ник. Если ФИО
  совпало с найденным человеком компании — это его личный канал (вероятно).
- Email → локальная часть (`ivan.petrov@`) сравнивается с транслитом ФИО
  людей компании: совпали все слова — почта вероятно его.

Всё, что здесь возвращается, — гипотеза с основанием, а не подтверждённый
факт: совпадение ФИО и ника бывает у тёзок. Поэтому guessed/уверенность
проставляются вызывающим кодом, а не объявляются истиной.
"""
from __future__ import annotations

import re

_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu",
    "я": "ya",
}

LEGAL_FORMS = {"ооо", "оао", "зао", "пао", "ао", "ип", "нко", "гуп", "муп", "фгуп", "нао"}


def translit(text: str) -> str:
    return "".join(_TRANSLIT.get(ch, ch) for ch in (text or "").lower())


def name_tokens(name: str) -> set[str]:
    """Токены ФИО в латинице: «Петров Иван» → {petrov, ivan}."""
    words = re.findall(r"[a-zа-я0-9]+", (name or "").lower())
    return {translit(w) for w in words if w not in LEGAL_FORMS and len(w) >= 3}


def normalize_phone(raw: str) -> str:
    """Российский номер → 11 цифр с 7: «+7 (495) 123-45-67» → 74951234567."""
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 10:
        digits = "7" + digits
    if len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]
    return digits if len(digits) == 11 else ""


def name_matches(full_name: str, candidate: str) -> bool:
    """Совпадает ли ФИО человека с именем из Telegram (или из почты).

    Требуем, чтобы все значимые слова кандидата нашлися в ФИО: «Иван Петров»
    против «Петров Иван» — да; против «Петров» — нет (одна фамилия — мало,
    тёзок много).
    """
    person = name_tokens(full_name)
    other = name_tokens(candidate)
    if not person or len(other) < 2:
        return False
    return other.issubset(person)


def email_owner(email: str, people_names: list[str]) -> str | None:
    """Вероятный владелец почты по локальной части: ivan.petrov@ → «Петров Иван»."""
    email = (email or "").strip().lower()
    if "@" not in email:
        return None
    local = email.split("@", 1)[0]
    parts = [p for p in re.split(r"[._\-+\d]+", local) if len(p) >= 3]
    if len(parts) < 2:
        return None
    local_set = set(parts)
    for name in people_names or []:
        tokens = name_tokens(name)
        if local_set.issubset(tokens):
            return name
    return None


def lookup_phones(numbers: list[str], resolver=None) -> dict[str, dict]:
    """Телефоны → аккаунты Telegram. Возвращает только найденные.

    `resolver` — функция номер → {username, title}; по умолчанию userbot.
    """
    normalized = [n for n in (normalize_phone(x) for x in numbers or []) if n]
    if not normalized:
        return {}
    if resolver is None:
        from . import telegram_userbot  # noqa: PLC0415 — ленивый импорт

        resolver = telegram_userbot.resolve_phones
    try:
        found = resolver(normalized) or {}
    except Exception:  # noqa: BLE001 — userbot может быть недоступен
        return {}
    return {number: info for number, info in found.items() if info}
