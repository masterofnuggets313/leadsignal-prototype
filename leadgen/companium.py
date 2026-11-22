"""Телефон и почта компании по ИНН из карточки «Компаниум».

Зачем отдельный источник. Реестр ФНС даёт название, ОКВЭД и адрес, ЕГРЮЛ даёт
директора, но ни один из них не публикует телефон. Карточка без телефона не
лид: заказчику некуда звонить, и он справедливо считает такую выдачу пустой.
«Компаниум» собирает контакты из открытых источников и отдаёт их в разметке
`tel:` и `mailto:` прямо в секции «Контакты».

Правила, которые тут важны:

- Разметка, а не поиск по тексту. В карточке есть блок «Схожие компании» с
  чужими номерами, и регулярка по всей странице тащит их в результат.
  Поэтому берём только ссылки `tel:` внутри секции `id="contacts"`.
- Компания подтверждается по ИНН. Если поиск не привёл на карточку, значит
  юрлица нет или запрос отклонён: пустой результат честнее чужого телефона.
- Кэш на диск. Сервис ограничивает частоту, а один и тот же ИНН встречается
  в прогонах repeatedly. Без кэша повторный прогон упирается в отказ.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import requests

log = logging.getLogger(__name__)

BASE = "https://companium.ru"
CACHE_DIR = Path(__file__).resolve().parent.parent / "data" / "cache" / "companium"
CACHE_TTL = 30 * 24 * 60 * 60
MIN_INTERVAL = 3.0  # секунд между запросами без сессии: иначе адрес закроется
SESSION_INTERVAL = 1.0  # с сессией: 313 карточек подряд прошли без отказа
BLOCK_PAUSE = 90.0  # сколько ждать после отказа, прежде чем вернуться

# Свои и партнёрские домены в блоке «Веб-сайт» это не сайт компании:
# `checko.ru/company/.../edit/contacts` это ссылка «добавить контакты».
_NOT_COMPANY_SITE = ("checko.ru", "companium.ru", "vk.com/companium")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
}

_lock = threading.Lock()
_last_call = [0.0]
_blocked_until = [0.0]

# Куки, снятые из браузера после ручной проверки. Сервис закрывает адрес
# капчей после десятка запросов, и пройти её может только человек. Один
# пройденный вход даёт сессию, с которой обычные запросы идут дальше.
SESSION_FILE = Path(__file__).resolve().parent.parent / "data" / "cache" / "companium-session.json"


def load_session() -> requests.Session | None:
    """Сессия с куками из браузера. Нет файла — работаем без неё."""
    if not SESSION_FILE.exists():
        return None
    try:
        state = json.loads(SESSION_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    session = requests.Session()
    session.headers.update(HEADERS)
    for cookie in state.get("cookies") or []:
        session.cookies.set(
            cookie.get("name", ""),
            cookie.get("value", ""),
            domain=cookie.get("domain", ""),
            path=cookie.get("path", "/"),
        )
    return session


@dataclass
class Card:
    """Контакты одной компании. Пустые поля означают «не опубликованы»."""

    inn: str
    url: str = ""
    phones: list[str] = field(default_factory=list)
    emails: list[str] = field(default_factory=list)
    site: str = ""
    from_cache: bool = False
    note: str = ""

    @property
    def has_contacts(self) -> bool:
        return bool(self.phones or self.emails)

    def phone(self) -> str:
        return self.phones[0] if self.phones else ""

    def email(self) -> str:
        return self.emails[0] if self.emails else ""


def normalize_phone(raw: str) -> str:
    """Только цифры, ведущая 7. Пусто, если номер не похож на российский."""
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 11 and digits[0] in "78":
        digits = "7" + digits[1:]
    elif len(digits) == 10:
        digits = "7" + digits
    if len(digits) != 11 or not digits.startswith("7"):
        return ""
    return digits


def pretty_phone(digits: str) -> str:
    """+7 982 605-20-19. Так номер читается и так его ждут в карточке."""
    d = normalize_phone(digits)
    if not d:
        return ""
    return f"+7 {d[1:4]} {d[4:7]}-{d[7:9]}-{d[9:11]}"


def _section(html: str) -> str:
    """Кусок страницы от заголовка «Контакты» до следующей секции."""
    start = html.find('id="contacts"')
    if start < 0:
        return ""
    end = html.find("<section", start)
    return html[start : end if end > 0 else len(html)]


def parse(html: str, inn: str) -> Card:
    """Контакты из секции «Контакты». Чужие номера сюда не попадают."""
    card = Card(inn=inn)
    chunk = _section(html)
    if not chunk:
        card.note = "в карточке нет секции контактов"
        return card

    seen: set[str] = set()
    for raw in re.findall(r'href="tel:([^"]+)"', chunk):
        number = normalize_phone(raw)
        if number and number not in seen:
            seen.add(number)
            card.phones.append(number)

    for raw in re.findall(r'href="mailto:([^"?]+)"', chunk):
        address = raw.strip().lower()
        if "@" in address and address not in card.emails:
            card.emails.append(address)

    site = re.search(r"Веб-сайт</strong>(.{0,300})", chunk, re.S)
    if site:
        tail = site.group(1)
        # Прочерк стоит первым, когда сайта нет: дальше идёт уже следующий
        # блок карточки, и его ссылка к сайту компании отношения не имеет.
        dash = tail.find("&mdash;")
        href = re.search(r'href="(https?://[^"]+)"', tail)
        if href and (dash < 0 or href.start() < dash):
            candidate = href.group(1)
            if not any(bad in candidate for bad in _NOT_COMPANY_SITE):
                card.site = candidate

    if not card.has_contacts:
        card.note = "контакты не опубликованы"
    return card


def _cache_path(inn: str) -> Path:
    return CACHE_DIR / f"{inn}.json"


def read_cache(inn: str, ttl: int = CACHE_TTL) -> Card | None:
    path = _cache_path(inn)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    # ttl=0 означает «любая запись старая»: так кэш отключается точечно,
    # без удаления файлов и без отдельного флага по всему модулю.
    if ttl <= 0 or time.time() - float(data.get("ts", 0)) > ttl:
        return None
    card = Card(
        inn=data.get("inn", inn),
        url=data.get("url", ""),
        phones=list(data.get("phones") or []),
        emails=list(data.get("emails") or []),
        site=data.get("site", ""),
        note=data.get("note", ""),
        from_cache=True,
    )
    return card


def write_cache(card: Card) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "ts": time.time(),
        "inn": card.inn,
        "url": card.url,
        "phones": card.phones,
        "emails": card.emails,
        "site": card.site,
        "note": card.note,
    }
    try:
        _cache_path(card.inn).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError as exc:
        log.warning("companium cache %s: %s", card.inn, exc)


def _min_interval() -> float:
    """Пауза между запросами. С сессией она короче.

    Без сессии сервис закрывает адрес капчей после десятка запросов, поэтому
    держим 3 секунды. После ручного входа 313 карточек подряд прошли без
    единого отказа, и держать паузу стало незачем: прогон на 200 компаний
    ждал лишних 10 минут.
    """
    return SESSION_INTERVAL if SESSION_FILE.exists() else MIN_INTERVAL


def _throttle() -> None:
    """Держим паузу между запросами, в том числе из разных потоков.

    После отказа сервиса пауза вырастает: продолжать долбить бессмысленно,
    а один отказ на 10 запросов превращается в отказ на весь прогон.
    """
    with _lock:
        now = time.time()
        wait = _min_interval() - (now - _last_call[0])
        if _blocked_until[0] > now:
            wait = max(wait, _blocked_until[0] - now)
        if wait > 0:
            time.sleep(wait)
        _last_call[0] = time.time()


def lookup(
    inn: str,
    *,
    timeout: int = 20,
    use_cache: bool = True,
    session: requests.Session | None = None,
) -> Card:
    """Карточка компании по ИНН. Ошибки не бросает: причина уходит в `note`.

    Отказ сервиса и отсутствие контактов это разные факты, и в карточке лида
    они должны выглядеть по-разному. Поэтому наружу летит объект, а не
    исключение.
    """
    inn = (inn or "").strip()
    if len(inn) not in (10, 12) or not inn.isdigit():
        return Card(inn=inn, note="ИНН не похож на настоящий")

    if use_cache:
        cached = read_cache(inn)
        if cached is not None:
            return cached

    # Предохранитель. После отказа сервис закрыт на час, и продолжать спрашивать
    # значит превратить прогон на 50 компаний в получасовое ожидание пауз.
    # Один отказ уже случился, дальше идём мимо без сети.
    if _blocked_until[0] > time.time():
        return Card(inn=inn, note="сервис ограничил частоту запросов")

    _throttle()
    http = session or load_session() or requests
    if isinstance(http, requests.Session):
        http.headers.update(HEADERS)
    try:
        response = http.get(
            f"{BASE}/search",
            params={"query": inn},
            headers=HEADERS,
            timeout=timeout,
            allow_redirects=True,
        )
    except requests.RequestException as exc:
        log.info("companium %s: %s", inn, exc)
        return Card(inn=inn, note=f"сервис недоступен: {type(exc).__name__}")

    if response.status_code == 429:
        _blocked_until[0] = time.time() + BLOCK_PAUSE
        log.info("companium: отказ, дальше без сети %.0f с", BLOCK_PAUSE)
        return Card(inn=inn, note="сервис ограничил частоту запросов")
    if response.status_code >= 400:
        return Card(inn=inn, note=f"сервис ответил {response.status_code}")

    html = response.text or ""
    final_url = str(response.url or "")
    # Поиск не привёл на карточку: такого юрлица сервис не знает.
    if "/id/" not in final_url:
        card = Card(inn=inn, url=final_url, note="компания не найдена в сервисе")
        write_cache(card)
        return card
    # Карточка открылась, но про другую компанию: так бывает при нечётком
    # совпадении. Чужой телефон хуже отсутствия телефона.
    if inn not in html:
        card = Card(inn=inn, url=final_url, note="карточка не подтвердила ИНН")
        write_cache(card)
        return card

    card = parse(html, inn)
    card.url = final_url
    write_cache(card)
    return card


def warm(inns: list[str], *, use_cache: bool = True) -> dict[str, Card]:
    """Пакетная проверка. Нужна для прогрева кэша перед показом."""
    out: dict[str, Card] = {}
    for inn in inns:
        out[inn] = lookup(inn, use_cache=use_cache)
    return out
