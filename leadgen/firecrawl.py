"""Firecrawl: веб-поиск и разбор страниц через открытый API.

Работает без ключа (keyless-лимит около 1000 кредитов в месяц); с ключом
FIRECRAWL_API_KEY лимиты выше. Нужен там, где наш websearch (Bing/DDG) не
справляется: поиск сайта компании по названию и ИНН, разбор JS-страниц.

Модуль не притворяется, что поиск всегда работает: пустой список — это
«не нашлось или не пустили», а не «ничего нет».
"""
from __future__ import annotations

import logging
import os
import time

import requests

log = logging.getLogger(__name__)

BASE = "https://api.firecrawl.dev/v2"
TIMEOUT = 60
_MIN_INTERVAL = 3.0
_last = 0.0
_CACHE: dict[str, list[dict]] = {}


def _headers() -> dict:
    headers = {"Content-Type": "application/json"}
    key = (os.environ.get("FIRECRAWL_API_KEY") or "").strip()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    return headers


def _throttle() -> None:
    global _last
    now = time.time()
    if now - _last < _MIN_INTERVAL:
        time.sleep(_MIN_INTERVAL - (now - _last))
    _last = time.time()


def search(query: str, limit: int = 5, timeout: int = TIMEOUT) -> list[dict]:
    """Веб-поиск. Возвращает [{url, title, description}]."""
    query = (query or "").strip()
    if not query:
        return []
    if query in _CACHE:
        return _CACHE[query][:limit]
    _throttle()
    response = None
    for attempt in (1, 2):
        try:
            response = requests.post(
                f"{BASE}/search",
                json={"query": query, "limit": limit},
                headers=_headers(),
                timeout=timeout,
            )
        except requests.RequestException as exc:
            log.warning("firecrawl search: %s", exc)
            return []
        if response.status_code != 429:
            break
        # Лимит частоты: ждём и пробуем ещё раз, потом сдаёмся.
        log.info("firecrawl search: 429, пауза перед повтором")
        time.sleep(6)
    if response is None or response.status_code != 200:
        log.warning("firecrawl search: HTTP %s", response.status_code if response is not None else "?")
        return []
    try:
        data = response.json().get("data", {}).get("web", []) or []
    except ValueError:
        return []
    _CACHE[query] = data
    return data[:limit]


def scrape(url: str, timeout: int = TIMEOUT) -> str:
    """Текст страницы в markdown. Пустая строка — не получилось."""
    url = (url or "").strip()
    if not url:
        return ""
    _throttle()
    try:
        response = requests.post(
            f"{BASE}/scrape",
            json={"url": url, "formats": ["markdown"]},
            headers=_headers(),
            timeout=timeout,
        )
    except requests.RequestException as exc:
        log.warning("firecrawl scrape: %s", exc)
        return ""
    if response.status_code != 200:
        log.warning("firecrawl scrape: HTTP %s на %s", response.status_code, url[:80])
        return ""
    try:
        return str(response.json().get("data", {}).get("markdown") or "")
    except ValueError:
        return ""
