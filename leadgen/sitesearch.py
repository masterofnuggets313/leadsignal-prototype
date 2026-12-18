"""Поиск сайта компании по названию и ИНН + проверка сходства.

Реестр ФНС не отдаёт сайт: у компании из реестра домена нет вовсе, и обход
сайта пропускается. Здесь мы пытаемся найти сайт сами: спрашиваем поисковик,
отбрасываем агрегаторы (rusprofile, checko, spark и прочие каталоги) и
считаем сходство кандидата с компанией.

Сходство — не гадание, а сумма признаков:
  ИНН на странице          0.55  (самый сильный признак)
  слова названия на странице 0.45 × доля совпавших слов
  слово названия в домене   0.10
Порог 0.51: ниже — сайт не берём. Ошибка тут дорогая: чужой сайт в карточке
означает чужие контакты и звонок не тому человеку.
"""
from __future__ import annotations

import logging
import re
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from . import firecrawl
from .discovery import AGGREGATORS, AGGREGATOR_SUFFIXES

log = logging.getLogger(__name__)

THRESHOLD = 0.51
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

LEGAL_FORMS = {
    "ооо", "оао", "зао", "пао", "ао", "ип", "нко", "гуп", "муп", "фгуп", "нао", "тоо",
}
# Юрлица-агрегаторы, которые встречались в выдаче поиска по ИНН.
EXTRA_AGGREGATORS = {
    "checko.ru", "saby.ru", "companium.ru", "olan.ru", "credinform.ru",
    "moedelo.org", "klerk.ru", "spark-interfax.ru", "vbankcenter.ru",
    "b2b.house", "seldon.ru", "synapsenet.ru", "injust.ru", "1cont.ru",
    "vbr.ru", "yandex.by", "yandex.com", "yandex.kz", "yandex.ua",
}


_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu",
    "я": "ya",
}


def _translit(text: str) -> str:
    return "".join(_TRANSLIT.get(ch, ch) for ch in (text or "").lower())


def _norm(text: str) -> str:
    return re.sub(r"[^a-zа-я0-9]+", " ", (text or "").lower()).strip()


def _tokens(name: str) -> list[str]:
    words = re.findall(r"[a-zа-я0-9]+", (name or "").lower())
    return [w for w in words if w not in LEGAL_FORMS and len(w) >= 3]


def is_aggregator(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    # Поддомены вроде kontragent.vbr.ru или yandex.by — это тоже каталоги.
    if "kontragent." in host or "yandex." in host:
        return True
    for agg in list(AGGREGATORS) + list(EXTRA_AGGREGATORS):
        if host == agg or host.endswith("." + agg):
            return True
    return any(host.endswith(suffix) for suffix in AGGREGATOR_SUFFIXES)


def similarity(name: str, inn: str, text: str, url: str = "") -> tuple[float, list[str]]:
    """Оценка 0..1, насколько страница относится к компании."""
    text_n = _norm(text)
    host = (urlparse(url).hostname or "").lower().replace("-", "")
    score = 0.0
    reasons: list[str] = []

    if inn and inn in (text or ""):
        score += 0.55
        reasons.append("ИНН на странице")

    tokens = _tokens(name)
    if tokens:
        found = [t for t in tokens if t in text_n]
        coverage = len(found) / len(tokens)
        score += 0.55 * coverage
        if coverage >= 0.999:
            reasons.append("название совпало полностью")
        elif found:
            reasons.append(f"слова названия: {len(found)}/{len(tokens)}")
        domain_match = bool(host and any(_translit(t) in host or t in host for t in tokens))
        if domain_match:
            score += 0.10
            reasons.append("домен содержит слово названия")
        # Однословное название («Высота», «Импульс») встречается в тексте
        # любого сайта. Без домена это не подтверждение, а совпадение слова.
        if len(tokens) == 1 and not domain_match and not (inn and inn in (text or "")):
            score = min(score, 0.45)

    return min(1.0, round(score, 2)), reasons


def _fetch_text(url: str, timeout: int = 12) -> str:
    # Адрес приходит из выдачи поисковика, а не от человека: он может вести
    # на localhost или внутреннюю сеть. safe_get проверяет каждый редирект
    # (а не только первый адрес) и режет приватные IP — это закрывает SSRF.
    from .netguard import safe_get

    try:
        response = safe_get(url, timeout=timeout, headers={"User-Agent": UA})
        if response is None or response.status_code >= 400:
            return ""
        soup = BeautifulSoup(response.text, "html.parser")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        return soup.get_text(" ", strip=True)[:30000]
    except Exception:  # noqa: BLE001 — чужой сайт, любой сбой
        return ""


def find_site(
    name: str,
    inn: str = "",
    searcher=None,
    fetcher=None,
    threshold: float = THRESHOLD,
    limit: int = 6,
) -> dict | None:
    """Найти сайт компании. Возвращает {site, score, reasons} или None.

    `searcher` и `fetcher` подменяются в тестах.
    """
    name = (name or "").strip()
    if not name:
        return None
    searcher = searcher or firecrawl.search
    fetcher = fetcher or _fetch_text

    queries = [f'"{name}" {inn}'.strip(), f'"{name}" официальный сайт']
    seen: set[str] = set()
    best: dict | None = None

    for query in queries:
        try:
            hits = searcher(query, limit=limit) or []
        except Exception as exc:  # noqa: BLE001 — поиск может упасть
            log.warning("поиск сайта «%s» упал: %s", query[:60], exc)
            continue
        for hit in hits:
            url = (hit.get("url") or "").strip()
            if not url or url in seen:
                continue
            seen.add(url)
            if is_aggregator(url):
                continue
            text = fetcher(url)
            if not text:
                continue
            score, reasons = similarity(name, inn, text, url)
            if best is None or score > best["score"]:
                best = {"site": url, "score": score, "reasons": reasons}
        if best and best["score"] >= threshold:
            return best

    if best and best["score"] >= threshold:
        return best
    return None
