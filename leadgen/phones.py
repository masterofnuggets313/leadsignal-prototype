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

# Номер без кода страны: «(495) 123-45-67», «812 123 45 67». Так пишут на
# половине сайтов малого бизнеса, и без этого шаблона такие компании
# оставались без телефона вообще. Разделитель после кода города обязателен:
# он и отличает номер от ИНН, ОГРН и даты, где цифры идут подряд.
_BARE_RE = re.compile(
    r"(?<![\d+])(?:\(\d{3,5}\)|\d{3,5})[\s\-]\d{3}[\s\-]?\d{2}[\s\-]?\d{2}(?!\d)"
)

# Сколько цифр минимум в номере. Меньше — это не телефон.
MIN_DIGITS = 10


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


# Коды городов РФ начинаются с 3, 4 или 8, мобильные с 9. Десять цифр,
# начинающихся с другой цифры, это ИНН, ОГРН, дата или мусор из PDF.
# Проверка появилась после живого случая: из PDF с политикой
# конфиденциальности извлекся «номер» 72000000000, и он попал в карточку.
_NATIONAL_FIRST = "3489"


def normalize_any(raw: str) -> str:
    """Любой номер к виду `7XXXXXXXXXX`. Не мобильный — тоже номер.

    Отличие от `normalize`: там фильтр по префиксу, потому что `+7 495 ...`
    в Telegram не встречается и запрос к userbot'у был бы потрачен зря.
    Здесь наоборот: городской номер — это рабочий телефон компании, и в
    карточке он нужен. Смешивать нельзя, поэтому две функции.

    На вход идет не только текст страницы, но и содержимое PDF, скриптов и
    виджетов, поэтому номер проверяется на правдоподобие: код города или
    мобильный префикс, и не нулевой хвост. Без этого в карточку попадали
    номера, которых не существует, и клиент звонил в пустоту.
    """
    digits = re.sub(r"\D", "", raw or "")

    # Беларусь: 375 и код оператора. Отдельной веткой, потому что проверка
    # ниже про российские коды городов, и к Минску она не применяется.
    if len(digits) == 12 and digits.startswith("375"):
        return digits if digits[3:5] in ("25", "29", "33", "44") else ""

    if len(digits) == 11 and digits[0] in "78":
        num = "7" + digits[1:]
    elif len(digits) == 10:
        num = "7" + digits
    else:
        return ""

    national = num[1:]
    if national[0] not in _NATIONAL_FIRST:
        return ""
    if national[-7:] == "0000000":
        return ""
    return num


def extract_any(text: str, tel_links: list[str] | None = None) -> list[str]:
    """Все телефоны со страницы, включая городские и 8-800, без дублей.

    Три захода, от самого надёжного к самому шумному: `tel:`-ссылки (номер
    записан машинно), номера с кодом страны, номера без кода. Порядок важен:
    первый найденный вариант попадает в карточку как основной.
    """
    out: list[str] = []
    candidates = list(tel_links or [])
    candidates += _ANY_RE.findall(text or "")
    candidates += _BY_RE.findall(text or "")
    candidates += _BARE_RE.findall(text or "")
    for raw in candidates:
        num = normalize_any(raw)
        if num and num not in out:
            out.append(num)
    return out


def digits(raw: str) -> str:
    """Только цифры. Телефон сравнивают по ним, а не по форматированию."""
    return re.sub(r"\D", "", raw or "")


def same_number(left: str, right: str) -> bool:
    """Один и тот же номер в разной записи.

    `+7 (495) 123 45 67`, `8 495 123 45 67` и `74951234567` — это один
    телефон. Сравнение по последним 10 цифрам: код страны и ведущая восьмерка
    пишутся по-разному, а остальное совпадает.
    """
    a, b = digits(left), digits(right)
    if len(a) < MIN_DIGITS or len(b) < MIN_DIGITS:
        return False
    return a[-10:] == b[-10:]


def looks_like_phone(raw: str) -> bool:
    """Похоже ли значение на номер. Нужно, чтобы выбрать способ сравнения."""
    return len(digits(raw)) >= MIN_DIGITS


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

