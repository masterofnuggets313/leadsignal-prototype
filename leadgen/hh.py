"""hh.ru как источник сигнала найма. Без API, без ключей, без браузера.

Ключевой факт: hh отдаёт всю выдачу структурированным JSON внутри самой страницы,
в <template id="HH-Lux-InitialState">. Поэтому api.hh.ru не нужен — он отдаёт 403
анонимно, а страница поиска отдаёт 200 с полными данными.

Если hh начнёт отдавать капчу, источник честно сообщит об этом, а не вернёт пустоту.
"""
from __future__ import annotations

import html
import json
import logging
import re
import time
from dataclasses import dataclass, field

import requests

from .normalize import clean_spaces

log = logging.getLogger(__name__)

SEARCH_URL = "https://hh.ru/search/vacancy"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

_STATE_RE = re.compile(
    r'<template[^>]*id="HH-Lux-InitialState"[^>]*>(.*?)</template>', re.S
)

AREA_RUSSIA = 113
AREA_MOSCOW = 1
AREA_SPB = 2

# Кадровые агентства публикуют вакансии за клиентов и всегда всплывают в любом
# поиске по ролям. Как лид они бесполезны: решение принимает не та компания,
# что указана в вакансии. Отсекаем по названию — грубо, но на прототипе честно.
_AGENCY_MARKERS = (
    "кадров",
    "рекрут",
    "hr ",
    "hr-",
    "персонал",
    "стаффинг",
    "подбор ",
    "агентство",
)


@dataclass
class HiringSignal:
    """Компания, которая прямо сейчас нанимает — то есть у неё есть бюджет."""

    employer_id: str
    company: str
    area: str
    vacancies: int
    roles: list[str] = field(default_factory=list)
    employer_url: str = ""
    sample_vacancy_url: str = ""
    total_open: int | None = None
    # Дата публикации самой свежей триггерной вакансии (ISO, YYYY-MM-DD).
    # hh отдаёт `publicationTime`; раньше поле выбрасывалось, и у повода
    # «вакансия» не было даты — в модели ТЗ она обязательна.
    published_at: str = ""

    @property
    def trigger_share(self) -> float | None:
        """Доля триггерной роли во всём найме компании.

        Это и есть сила сигнала: 16 из 267 значит «перестраивают отдел продаж»,
        а 2 из 6138 значит «одна вакансия в конвейере». Первое — повод писать,
        второе — шум.
        """
        if not self.total_open:
            return None
        return self.vacancies / self.total_open

    @property
    def icp_band(self) -> str:
        """Годится ли компания вообще под холодный аутрич.

        Гиганты (Ozon, МТС, Альфа-Банк) нанимают тысячами, но решения там
        принимаются тендером и закупкой — письмо от неизвестного вендора
        туда не доходит. Для SDR-замещающего продукта это анти-ICP.
        """
        if self.total_open is None:
            return "?"
        if self.total_open > 800:
            return "enterprise"
        if self.total_open >= 80:
            return "mid"
        return "smb"

    @property
    def is_agency(self) -> bool:
        name = self.company.lower()
        return any(marker in name for marker in _AGENCY_MARKERS)

    @property
    def strength(self) -> str:
        """Насколько сигнал вообще заслуживает письма.

        Доля без абсолютного порога врёт: «1 из 1» даёт 100%, но это одна
        вакансия, а не перестройка функции. Поэтому сначала смотрим на
        абсолютное число триггерных ролей, и только потом на долю.
        """
        if self.is_agency:
            return "agency"
        if self.total_open is None:
            # Не смогли узнать общий найм — это не повод выбрасывать компанию.
            # Две и более триггерных роли сами по себе достаточный повод.
            return "unverified" if self.vacancies >= 2 else "?"
        if self.total_open > 800:
            return "enterprise"
        if self.vacancies >= 3:
            return "hot"
        if self.vacancies >= 2:
            return "warm"
        if self.total_open >= 5:
            return "weak"
        return "micro"

    def as_row(self) -> dict:
        share = self.trigger_share
        return {
            "employer_id": self.employer_id,
            "company": self.company,
            "area": self.area,
            "vacancies_in_query": self.vacancies,
            "total_open": "" if self.total_open is None else self.total_open,
            "trigger_share_pct": "" if share is None else round(share * 100, 1),
            "icp_band": self.icp_band,
            "strength": self.strength,
            "roles": "; ".join(self.roles[:5]),
            "employer_url": self.employer_url,
            "sample_vacancy_url": self.sample_vacancy_url,
        }


class HhError(RuntimeError):
    pass


@dataclass
class EmployerProfile:
    """Что hh знает о компании помимо вакансий.

    Ключевое поле — domain: это вход в существующий пайплайн (обход сайта,
    паттерны почты, MX-проверка). Без домена сигнал найма остаётся
    занимательным фактом, а не лидом.
    """

    employer_id: str
    name: str = ""
    domain: str = ""
    site_url: str = ""
    industries: list[str] = field(default_factory=list)
    size_category: str = ""
    description: str = ""
    rating: float | None = None
    rating_count: int | None = None
    active_vacancies: int | None = None
    address: str = ""
    accredited_it: bool = False
    badges: list[str] = field(default_factory=list)

    def as_row(self) -> dict:
        return {
            "employer_id": self.employer_id,
            "name": self.name,
            "domain": self.domain,
            "site_url": self.site_url,
            "industries": "; ".join(self.industries),
            "size": self.size_category,
            "rating": "" if self.rating is None else self.rating,
            "rating_count": "" if self.rating_count is None else self.rating_count,
            "active_vacancies": "" if self.active_vacancies is None else self.active_vacancies,
            "accredited_it": self.accredited_it,
            "address": self.address,
        }


def _session() -> requests.Session:
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.5",
            "Accept": "text/html,application/xhtml+xml",
        }
    )
    return session


def parse_initial_state(page_html: str) -> dict | None:
    """Достаёт JSON состояния из HTML страницы."""
    match = _STATE_RE.search(page_html)
    if not match:
        return None
    try:
        return json.loads(html.unescape(match.group(1)))
    except json.JSONDecodeError:
        return None


def search_vacancies(
    text: str,
    area: int = AREA_RUSSIA,
    pages: int = 2,
    per_page: int = 50,
    delay: float = 1.5,
    timeout: int = 25,
) -> list[dict]:
    """Возвращает сырые элементы выдачи, без дублей по vacancyId."""
    session = _session()
    seen: dict[str, dict] = {}
    total: int | None = None

    for page in range(pages):
        params = {"text": text, "area": area, "items_on_page": per_page, "page": page}
        state = None
        for attempt in (1, 2):
            try:
                response = session.get(SEARCH_URL, params=params, timeout=timeout)
            except requests.RequestException as exc:
                log.warning("hh: страница %d не загрузилась (%s), попытка %d", page, exc, attempt)
                time.sleep(delay * attempt)
                continue

            if response.status_code != 200:
                raise HhError(f"hh вернул HTTP {response.status_code} на странице {page}")

            state = parse_initial_state(response.text)
            if state is None:
                if "captcha" in response.text.lower():
                    raise HhError(
                        "hh показал капчу. Нужен браузер (Marty Bridge) или пауза в прогоне."
                    )
                raise HhError(
                    "на странице нет HH-Lux-InitialState — hh сменил разметку, парсер устарел"
                )

            # hh изредка отдаёт 200 с пустой выдачей на непустом запросе.
            # Без этой проверки такая страница молча съедает половину сигнала.
            if (state.get("vacancySearchResult") or {}).get("vacancies"):
                break
            log.warning("hh: страница %d пришла пустой, повтор", page)
            time.sleep(delay * attempt)

        if state is None:
            log.warning("hh: страница %d так и не загрузилась", page)
            break

        result = state.get("vacancySearchResult") or {}
        if total is None:
            total = result.get("totalResults")
        items = result.get("vacancies") or []
        if not items:
            break

        for item in items:
            vacancy_id = item.get("vacancyId")
            if vacancy_id and vacancy_id not in seen:
                seen[vacancy_id] = item

        if total is not None and len(seen) >= total:
            break
        if page + 1 < pages:
            time.sleep(delay)

    log.info("hh: «%s» — собрано %d вакансий (всего по запросу: %s)", text, len(seen), total)
    return list(seen.values())


def _company_of(item: dict) -> dict:
    return item.get("company") or {}


def _publication_date(item: dict) -> str:
    """Дата публикации вакансии из выдачи hh: '2026-12-16T12:50:16.997+03:00'."""
    raw = item.get("publicationTime")
    if isinstance(raw, dict):
        raw = raw.get("$") or ""
    text = str(raw or "")
    return text[:10] if len(text) >= 10 and text[4] == "-" else ""


def aggregate_by_company(items: list[dict]) -> list[HiringSignal]:
    """Схлопывает вакансии в компании: кто нанимает и насколько интенсивно."""
    buckets: dict[str, HiringSignal] = {}

    for item in items:
        company = _company_of(item)
        employer_id = str(company.get("id") or "").strip()
        name = (company.get("name") or "").strip()
        if not employer_id or not name:
            continue

        area = ((item.get("area") or {}).get("name") or "").strip()
        vacancy_id = item.get("vacancyId")
        vacancy_url = f"https://hh.ru/vacancy/{vacancy_id}" if vacancy_id else ""

        signal = buckets.get(employer_id)
        if signal is None:
            buckets[employer_id] = HiringSignal(
                employer_id=employer_id,
                company=name,
                area=area,
                vacancies=1,
                roles=[(item.get("name") or "").strip()][:1],
                employer_url=f"https://hh.ru/employer/{employer_id}",
                sample_vacancy_url=vacancy_url,
                published_at=_publication_date(item),
            )
            continue

        signal.vacancies += 1
        published = _publication_date(item)
        if published and published > (signal.published_at or ""):
            signal.published_at = published
        role = (item.get("name") or "").strip()
        if role and role not in signal.roles and len(signal.roles) < 5:
            signal.roles.append(role)
        if not signal.sample_vacancy_url:
            signal.sample_vacancy_url = vacancy_url

    return sorted(buckets.values(), key=lambda s: s.vacancies, reverse=True)


def hiring_signals(
    text: str,
    area: int = AREA_RUSSIA,
    pages: int = 2,
    per_page: int = 50,
    delay: float = 1.5,
) -> list[HiringSignal]:
    items = search_vacancies(text, area=area, pages=pages, per_page=per_page, delay=delay)
    return aggregate_by_company(items)


def company_total_vacancies(employer_id: str, timeout: int = 25) -> int | None:
    """Сколько всего открытых вакансий у компании — это и есть сила сигнала.

    Один запрос на компанию: поиск с фильтром employer_id, из ответа берём
    только totalResults, поэтому items_on_page=1.
    """
    session = _session()
    for attempt in (1, 2):
        try:
            response = session.get(
                SEARCH_URL,
                params={"employer_id": employer_id, "items_on_page": 1},
                timeout=timeout,
            )
        except requests.RequestException as exc:
            log.warning("hh: employer %s — %s (попытка %d)", employer_id, exc, attempt)
            time.sleep(1.5 * attempt)
            continue
        if response.status_code != 200:
            return None
        state = parse_initial_state(response.text)
        if state is None:
            return None
        total = (state.get("vacancySearchResult") or {}).get("totalResults")
        if total is not None:
            return total
        time.sleep(1.5 * attempt)
    return None


_BAND_ORDER = {"mid": 3, "smb": 2, "enterprise": 1, "?": 0}
_STRENGTH_ORDER = {
    "hot": 6,
    "warm": 5,
    "unverified": 5,
    "weak": 3,
    "micro": 2,
    "enterprise": 1,
    "agency": 0,
    "?": 0,
}


def rank_key(signal: HiringSignal) -> tuple:
    """Порядок выдачи: сначала те, кому реально можно писать.

    Приоритет не «кто больше нанимает», а «у кого триггер плотнее и при этом
    компания достижима холодным письмом».
    """
    return (
        _STRENGTH_ORDER.get(signal.strength, 0),
        _BAND_ORDER.get(signal.icp_band, 0),
        round(signal.trigger_share or 0.0, 4),
        signal.vacancies,
    )


def enrich_with_totals(
    signals: list[HiringSignal], top_n: int = 20, delay: float = 1.5
) -> list[HiringSignal]:
    """Досчитывает общее число вакансий у верхушки и пересортировывает по силе сигнала."""
    for index, signal in enumerate(signals[:top_n]):
        signal.total_open = company_total_vacancies(signal.employer_id)
        if index + 1 < min(top_n, len(signals)):
            time.sleep(delay)
    return sorted(signals, key=rank_key, reverse=True)


_TAG_RE = re.compile(r"<[^>]+>")


def _plain_text(raw: str, limit: int = 400) -> str:
    text = _TAG_RE.sub(" ", raw or "")
    text = html.unescape(text)
    return clean_spaces(text)[:limit]


def employer_profile(employer_id: str, timeout: int = 25) -> EmployerProfile | None:
    """Профиль компании со страницы работодателя. Без API и без ключей.

    hh отдаёт employerInfo прямо в HTML: домен, отрасль, размер, описание,
    рейтинг, число активных вакансий. Домен здесь — самое ценное поле.
    """
    session = _session()
    try:
        response = session.get(f"https://hh.ru/employer/{employer_id}", timeout=timeout)
    except requests.RequestException as exc:
        log.warning("hh: профиль %s — %s", employer_id, exc)
        return None
    if response.status_code != 200:
        return None

    state = parse_initial_state(response.text)
    if state is None:
        return None

    info = state.get("employerInfo") or {}
    if not info:
        return None

    site = info.get("site") or {}
    hostname = (site.get("hostname") or "").strip().lower()
    if hostname.startswith("www."):
        hostname = hostname[4:]

    industries = []
    for item in info.get("industries") or []:
        if isinstance(item, dict):
            # hh кладёт человекочитаемое название в trl, а не в name.
            label = item.get("trl") or item.get("name") or item.get("title") or ""
            if label:
                industries.append(str(label))
        elif isinstance(item, str):
            industries.append(item)

    rating = rating_count = None
    schema = state.get("employerOrganizationSchema") or {}
    aggregate = schema.get("aggregateRating") or {}
    if aggregate.get("ratingValue"):
        try:
            rating = float(aggregate["ratingValue"])
        except (TypeError, ValueError):
            rating = None
    if aggregate.get("ratingCount"):
        try:
            rating_count = int(aggregate["ratingCount"])
        except (TypeError, ValueError):
            rating_count = None

    active = state.get("activeEmployerVacancyCount")

    badges = []
    for item in (info.get("badges") or {}).get("badge") or []:
        if isinstance(item, dict):
            text = item.get("description") or ""
            position = item.get("position")
            if text and position:
                text = f"{text} — место {position}"
            if text:
                badges.append(str(text))

    return EmployerProfile(
        employer_id=str(info.get("id") or employer_id),
        name=(info.get("name") or "").strip(),
        domain=hostname,
        site_url=(site.get("href") or "").strip(),
        industries=industries,
        size_category=(info.get("sizeCategory") or "").strip(),
        description=_plain_text(info.get("description") or ""),
        rating=rating,
        rating_count=rating_count,
        active_vacancies=active if isinstance(active, int) else None,
        address=(info.get("address") or "").strip(),
        accredited_it=bool(info.get("accreditedITEmployer")),
        badges=badges,
    )
