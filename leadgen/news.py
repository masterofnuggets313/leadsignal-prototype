"""Новости как повод: свежие публикации о компании через Firecrawl Search.

Повод — это событие, из-за которого звонок уместен. Закупка и вакансия уже
есть; третий источник по ТЗ — новости: переезд, новый филиал, смена
поставщика, запуск производства.

Поиск идёт через Firecrawl (ключ FIRECRAWL_API_KEY или keyless-лимит).
Агрегаторы (реестры, вакансии, объявления) отбрасываются: это не новости.
Дата берётся из сниппета, если она там есть; без даты новость всё равно
годится как повод, просто помечается без даты.
"""
from __future__ import annotations

import logging
import re
from datetime import date

from . import firecrawl

log = logging.getLogger(__name__)

# Что не новость: реестры, вакансии, объявления, соцсети, маркетплейсы.
# СМИ (Коммерсант, РБК, Forbes) сюда НЕ входят — они и есть источники новостей.
NOT_NEWS = {
    "rusprofile.ru", "list-org.com", "audit-it.ru", "zachestnyibiznes.ru", "spark-interfax.ru",
    "kontur.ru", "nalog.ru", "egrul.nalog.ru", "sbis.ru", "banki.ru",
    "checko.ru", "saby.ru", "companium.ru", "olan.ru", "credinform.ru", "moedelo.org",
    "klerk.ru", "vbr.ru", "1cont.ru", "injust.ru", "synapsenet.ru", "seldon.ru",
    "avito.ru", "ozon.ru", "wildberries.ru", "tiu.ru", "pulscen.ru", "satu.ru",
    "blizko.ru", "orgpage.ru", "zoon.ru", "2gis.ru", "yell.ru", "flamp.ru",
    "cataloxy.ru", "spr.ru", "tomato.ru",
    "hh.ru", "rabota.ru", "superjob.ru", "zarplata.ru", "gorodrabot.ru", "trud.com",
    "zakupki.gov.ru", "roseltorg.ru", "sberbank-ast.ru", "rts-tender.ru", "etp-ets.ru",
    "b2b-center.ru", "fabrikant.ru",
    "vk.com", "ok.ru", "t.me", "telegram.me", "youtube.com", "rutube.ru", "dzen.ru",
    "wikipedia.org", "yandex.ru", "google.com", "mail.ru", "rambler.ru", "bing.com",
    "facebook.com", "instagram.com", "linkedin.com", "twitter.com", "x.com",
}

MONTHS = {
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6,
    "июля": 7, "августа": 8, "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
}

LEGAL_FORMS = {"ооо", "оао", "зао", "пао", "ао", "ип", "нко", "гуп", "муп", "фгуп", "нао"}


def _tokens(name: str) -> list[str]:
    words = re.findall(r"[a-zа-я0-9]+", (name or "").lower())
    return [w for w in words if w not in LEGAL_FORMS and len(w) >= 3]


# Не статья: картинки, архивы. Раньше фильтр путей (/news, /article...)
# отбрасывал реальные статьи Коммерсанта (/doc/), РБК (/business/),
# Forbes (/biznes/); после его снятия поводом стали карточки каталогов
# (/companies/...) и страницы «о компании». Проверяем и то, и другое.
_FILE_SUFFIXES = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".zip", ".rar", ".exe", ".apk")
_ARTICLE_PATHS = ("/news/", "/novosti/", "/article", "/press/", "/media/", "/stati/", "/blog/", "/doc/", "/business/", "/biznes/")
_CATALOG_PATHS = (
    "/companies/", "/company/", "/kompanii/", "/about", "/o-kompanii", "/o-kompaniji",
    "/catalog", "/katalog", "/firm/", "/organizations", "/profil", "/contacts",
    "/kontakty", "/products", "/tovary", "/uslugi", "/clients", "/portfolio",
)
_NEWS_INDEX_END = ("/news", "/novosti", "/press", "/articles", "/media")


def is_news_url(url: str) -> bool:
    tail = (url.split("//", 1)[-1] if "//" in url else url).lower()
    path = tail.split("/", 1)[1] if "/" in tail else ""
    path = path.split("?", 1)[0].split("#", 1)[0].strip("/")
    if not path or path.endswith(_FILE_SUFFIXES):
        return False
    # rubrika/news — список новостей, а не публикация.
    if path.endswith(_NEWS_INDEX_END):
        return False
    # каталог компании без явного признака статьи — не новость.
    if any(m in ("/" + path) for m in _CATALOG_PATHS) and not any(m in ("/" + path) for m in _ARTICLE_PATHS):
        return False
    return True


# Слова, без которых заголовок карточки каталога не похож на событие.
_NEWS_TITLE_WORDS = (
    "банкрот", "интеграц", "партнер", "сотруднич", "контракт", "сделк", "приобрет",
    "откры", "запуск", "внедр", "назнач", "переезд", "филиал", "расшир", "подписал",
    "договор", "рост", "падени", "прибыл", "убыт", "входит", "топ ", "новост",
    "представ", "объявил", "инвестиц", "выход", "прода",
)


def is_newsy(title: str, url: str) -> bool:
    """Похожа ли выдача на публикацию о событии, а не на карточку сайта."""
    low_url = (url or "").lower()
    if any(m in low_url for m in _ARTICLE_PATHS):
        return True
    low_title = (title or "").lower()
    return any(word in low_title for word in _NEWS_TITLE_WORDS)


# Магазины и блоги — не новости о компании (например, обзор товара).
BAD_HOST_PARTS = ("shop", "store", "blog", "market", "sale")


def is_news_source(url: str) -> bool:
    host = (url.split("//", 1)[-1].split("/", 1)[0] or "").lower()
    if any(part in host for part in BAD_HOST_PARTS):
        return False
    return not any(host == agg or host.endswith("." + agg) for agg in NOT_NEWS)


def parse_date(text: str) -> str:
    """Найти дату в тексте: «12 декабря 2026», «12.12.2026», «2026-12-12»."""
    text = text or ""
    m = re.search(r"\b(\d{1,2})\s+(января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)\s+(\d{4})", text.lower())
    if m:
        return f"{m.group(3)}-{MONTHS[m.group(2)]:02d}-{int(m.group(1)):02d}"
    m = re.search(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b", text)
    if m:
        return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", text)
    if m:
        return m.group(0)
    return ""


# Заголовки-реестры и карточки компаний — это не новости.
_REGISTRY_RE = re.compile(
    r"(огрн|инн\b|реквизиты|егрюл|карточка компании|профиль компании|—\s*москва\s*—|"
    r"все новости с тегом|новости с тегом)",
    re.IGNORECASE,
)


def _is_own_site(url: str, domain: str) -> bool:
    if not domain:
        return False
    host = (url.split("//", 1)[-1].split("/", 1)[0] or "").lower()
    dom = domain.lower().strip().replace("www.", "")
    return host == dom or host.endswith("." + dom) or dom in host


def _match_hit(hit: dict, tokens: list[str], domain: str, today: date | None,
               max_age_days: int) -> dict | None:
    """Проверить одну выдачу: подходит ли она под правила новости о компании."""
    url = (hit.get("url") or "").strip()
    title = (hit.get("title") or "").strip()
    desc = (hit.get("description") or "").strip()
    if not url or not title:
        return None
    if not is_news_source(url) or not is_news_url(url) or _is_own_site(url, domain):
        return None
    if not is_newsy(title, url):
        return None
    if _REGISTRY_RE.search(title) or "/tag/" in url or "/tags/" in url:
        return None
    # Название компании должно быть в заголовке, а не только в сниппете:
    # иначе под «новость» попадает случайное упоминание.
    title_l = title.lower()
    if tokens and not all(t in title_l for t in tokens):
        return None
    published = str(hit.get("publishedDate") or hit.get("date") or "")
    when = parse_date(published) or parse_date(title + " " + desc)
    if when and today:
        try:
            age = (today - date.fromisoformat(when)).days
            if age < 0 or age > max_age_days:
                return None
        except ValueError:
            pass
    return {"title": title[:200], "url": url, "date": when, "description": desc[:300]}


def find_publications(
    name: str,
    inn: str = "",
    domain: str = "",
    searcher=None,
    today: date | None = None,
    limit: int = 6,
    max_age_days: int = 365,
) -> list[dict]:
    """Найти публикации о компании. Список {title, url, date, description}.

    Раньше возвращалась одна первая ссылка. Теперь — все подходящие из
    выдачи: у компании может быть несколько событий, и терять их незачем.
    Дубли по URL отсекаются.
    """
    name = (name or "").strip()
    if not name:
        return []
    searcher = searcher or firecrawl.search
    tokens = _tokens(name)

    out: list[dict] = []
    seen: set[str] = set()
    for query in (f'"{name}" новости', f'"{name}" {inn}'.strip()):
        try:
            hits = searcher(query, limit=limit) or []
        except Exception as exc:  # noqa: BLE001 — поиск может упасть
            log.warning("поиск новостей «%s»: %s", query[:50], exc)
            continue
        for hit in hits:
            item = _match_hit(hit, tokens, domain, today, max_age_days)
            if item is None or item["url"] in seen:
                continue
            seen.add(item["url"])
            out.append(item)
        if len(out) >= limit:
            break
    return out[:limit]


def find_news(
    name: str,
    inn: str = "",
    domain: str = "",
    searcher=None,
    today: date | None = None,
    limit: int = 6,
    max_age_days: int = 365,
) -> dict | None:
    """Первая подходящая публикация — прежний контракт для вызывающего кода."""
    items = find_publications(
        name, inn, domain, searcher=searcher, today=today,
        limit=limit, max_age_days=max_age_days,
    )
    return items[0] if items else None
