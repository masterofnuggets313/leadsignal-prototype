"""Адаптеры поиска публикаций о компании.

Каждый адаптер: запрос → список {url, title, description}. Адаптеры независимы:
упал один — остальные продолжают работать. Включение — в конфиге:

    news:
      adapters: [firecrawl, gdelt, rss]
      rss_feeds: ["https://example.ru/rss"]

- firecrawl — Firecrawl Search (ключ FIRECRAWL_API_KEY или keyless-лимит);
- gdelt — GDELT DOC 2.0 API (бесплатно, без ключа; пауза 5+ сек, по РФ почти пусто);
- rss — RSS-ленты из конфига, отбор по словам запроса в заголовке/описании.
"""
from __future__ import annotations

import logging
import time
import xml.etree.ElementTree as ET

log = logging.getLogger(__name__)

_GDELT_LAST = 0.0
GDELT_PAUSE = 6.0


def firecrawl_search(query: str, limit: int = 5) -> list[dict]:
    from . import firecrawl

    return firecrawl.search(query, limit=limit) or []


def gdelt_search(query: str, limit: int = 5) -> list[dict]:
    """GDELT DOC 2.0: бесплатно, без ключа, но не чаще раза в 5 секунд."""
    global _GDELT_LAST
    import requests

    wait = GDELT_PAUSE - (time.time() - _GDELT_LAST)
    if wait > 0:
        time.sleep(wait)
    _GDELT_LAST = time.time()
    try:
        response = requests.get(
            "https://api.gdeltproject.org/api/v2/doc/doc",
            params={
                "query": query,
                "mode": "artlist",
                "format": "json",
                "maxrecords": max(1, min(limit, 50)),
                "timespan": "3months",
            },
            timeout=25,
        )
        if response.status_code != 200:
            log.info("gdelt: HTTP %s", response.status_code)
            return []
        articles = response.json().get("articles", []) or []
    except Exception as exc:  # noqa: BLE001 — внешний сервис
        log.info("gdelt не ответил: %s", str(exc)[:120])
        return []
    out = []
    for article in articles:
        out.append({
            "url": article.get("url") or "",
            "title": article.get("title") or "",
            "description": article.get("seendate") or "",
        })
    return out


def rss_search(query: str, feeds: list[str] | None = None, limit: int = 5) -> list[dict]:
    """Поиск по RSS-лентам: заголовок или описание содержат все слова запроса."""
    import requests

    words = [w for w in (query or "").lower().replace('"', " ").split() if len(w) >= 3]
    if not words or not feeds:
        return []
    out: list[dict] = []
    for url in feeds:
        try:
            response = requests.get(url, timeout=15, headers={"User-Agent": "Mozilla/5.0"})
            if response.status_code != 200:
                continue
            root = ET.fromstring(response.content)
        except Exception:  # noqa: BLE001 — чужая лента, любой сбой
            continue
        for item in root.iter("item"):
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            desc = (item.findtext("description") or "").strip()
            if not link or not title:
                continue
            hay = (title + " " + desc).lower()
            if all(w in hay for w in words):
                out.append({"url": link, "title": title, "description": desc})
            if len(out) >= limit:
                return out
    return out


ADAPTERS = {
    "firecrawl": firecrawl_search,
    "gdelt": gdelt_search,
    "rss": rss_search,
}


def search_all(query: str, limit: int = 5, cfg: dict | None = None,
               adapters: dict | None = None) -> list[dict]:
    """Спросить все включённые адаптеры, склеить и убрать дубли по URL."""
    news_cfg = (cfg or {}).get("news") or {}
    enabled = (
        news_cfg.get("adapters")
        or ((cfg or {}).get("sources") or {}).get("news_adapters")
        or ["firecrawl"]
    )
    feeds = news_cfg.get("rss_feeds") or []
    registry = adapters or ADAPTERS

    results: list[dict] = []
    seen: set[str] = set()
    for name in enabled:
        fn = registry.get(name)
        if fn is None:
            continue
        try:
            hits = fn(query, feeds, limit) if name == "rss" else fn(query, limit)
        except Exception as exc:  # noqa: BLE001 — один адаптер не должен ронять остальные
            log.info("адаптер новостей %s: %s", name, str(exc)[:120])
            continue
        for hit in hits or []:
            url = (hit.get("url") or "").strip()
            if not url or url in seen:
                continue
            seen.add(url)
            results.append(hit)
    return results
