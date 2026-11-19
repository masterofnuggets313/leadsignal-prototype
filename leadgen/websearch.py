"""Веб-поиск: единственный способ найти профиль, не имея доступа к API сети.

Зачем отдельный модуль. У VK, Telegram и TenChat нет открытого поиска людей:
профиль по известному адресу читается, а найти адрес по ФИО — нечем.
Остаётся поисковик, и запрос там формулируется как у человека:
`"Иванов Иван" "Компания"` или `"Иванов Иван" site:vk.com`.

Почему DuckDuckGo Lite. Он отдаёт обычный HTML по POST, без JavaScript и без
ключа. Выдача уважает кавычки — проверено: по `"Шуляк Сергей Александрович"
"DSM Group"` приходят страницы именно про этого человека, а Bing на тот же
запрос отдаёт Википедию про однофамильцев.

Граница честно. DDG режет по IP: после ~6 запросов отдаёт капчу
«Select all squares containing a duck». С жилого адреса работает, с
датацентра — нет. Поэтому `available()` действительно делает пробный запрос
и запоминает результат, а не возвращает `True` из оптимизма.

Что модуль НЕ делает. Он не выдаёт результат поиска за контакт. Найденная
ссылка — кандидат; подтверждает её только чтение профиля
(`social.confirm_profile`), где должны найтись и человек, и компания.
"""
from __future__ import annotations

import html as html_module
import logging
import re
import time

import requests

log = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 LeadgenPrototype/0.1"
)

DDG_LITE = "https://lite.duckduckgo.com/lite/"

# Признак капчи: текст, который DDG показывает вместо выдачи.
_CAPTCHA = "complete the following challenge"

# Пауза между запросами: чаще — и капча приходит раньше.
_MIN_INTERVAL = 2.0
_last_call = 0.0

_CACHE: dict[str, list[dict]] = {}
_state: dict = {"checked": False, "ok": False, "reason": ""}


def _throttle() -> None:
    global _last_call
    wait = _MIN_INTERVAL - (time.time() - _last_call)
    if wait > 0:
        time.sleep(wait)
    _last_call = time.time()


def parse(html: str) -> list[dict]:
    """Разобрать выдачу DDG Lite. Чистая функция — её и проверяют тесты.

    Разметка простая: `result-link` — ссылка и заголовок, следующий
    `result-snippet` — описание. Регулярка на весь блок не годится:
    между ними служебные строки, поэтому идём по позициям.
    """
    if not html:
        return []

    results: list[dict] = []
    pattern = re.compile(
        r"<a[^>]+href=\"(?P<url>https?://[^\"]+)\"[^>]*class='result-link'>(?P<title>.*?)</a>",
        re.S,
    )
    for match in pattern.finditer(html):
        title = html_module.unescape(re.sub(r"<[^>]+>", "", match.group("title"))).strip()
        # Описание ищем до следующей ссылки, чтобы не приклеить чужое.
        tail = html[match.end(): match.end() + 2000]
        snippet = ""
        snip = re.search(r"class='result-snippet'>(.*?)</td>", tail, re.S)
        if snip:
            snippet = html_module.unescape(re.sub(r"<[^>]+>", "", snip.group(1))).strip()
        results.append(
            {
                "url": html_module.unescape(match.group("url")),
                "title": re.sub(r"\s+", " ", title),
                "snippet": re.sub(r"\s+", " ", snippet),
            }
        )
    return results


def search(query: str, limit: int = 10, timeout: int = 15) -> list[dict]:
    """Найти в вебе. Пустой список — не «ничего нет», а «не нашлось/не пустили»."""
    query = (query or "").strip()
    if not query:
        return []
    if query in _CACHE:
        return _CACHE[query][:limit]

    _throttle()
    try:
        resp = requests.post(
            DDG_LITE,
            data={"q": query},
            headers={
                "User-Agent": USER_AGENT,
                "Accept-Language": "ru,en;q=0.8",
                "Referer": "https://lite.duckduckgo.com/",
            },
            timeout=timeout,
        )
    except requests.RequestException as exc:
        _state.update(checked=True, ok=False, reason=f"сеть недоступна ({type(exc).__name__})")
        log.info("поиск не удался: %s", exc)
        return []

    body = resp.text or ""
    if _CAPTCHA in body.lower():
        _state.update(checked=True, ok=False, reason="поисковик требует капчу (лимит по IP)")
        log.warning("DDG отдал капчу — поиск недоступен с этого адреса")
        return []

    if resp.status_code != 200:
        _state.update(checked=True, ok=False, reason=f"поисковик ответил {resp.status_code}")
        return []

    _state.update(checked=True, ok=True, reason="")
    found = parse(body)
    _CACHE[query] = found
    return found[:limit]


def available(refresh: bool = False) -> tuple[bool, str]:
    """Работает ли поиск отсюда. Проверяется настоящим запросом."""
    if _state["checked"] and not refresh:
        return _state["ok"], _state["reason"]
    search("проверка связи", limit=1)
    return _state["ok"], _state["reason"]


def person_queries(full_name: str, company_name: str, domain: str) -> list[str]:
    """Запросы от точного к широкому. Порядок важен: лимит запросов мал.

    Кавычки обязательны: без них поисковик выдаёт однофамильцев-знаменитостей.
    """
    name = (full_name or "").strip()
    if not name:
        return []
    queries = []
    if company_name:
        queries.append(f'"{name}" "{company_name}"')
    if domain:
        queries.append(f'"{name}" {domain}')
    queries.append(f'"{name}" site:vk.com')
    queries.append(f'"{name}" site:t.me')
    return queries


def find_profiles(
    full_name: str, company_name: str, domain: str, max_queries: int = 2
) -> list[dict]:
    """Кандидаты в профили человека: ссылка + откуда она взялась.

    Возвращает найденные ссылки на соцсети и страницы, где они упомянуты.
    Ни одна из них ещё не подтверждена — это работа `social.confirm_profile`.
    """
    from . import social

    out: list[dict] = []
    seen: set[str] = set()

    for query in person_queries(full_name, company_name, domain)[:max_queries]:
        for hit in search(query):
            url = hit["url"]
            if url in seen:
                continue
            seen.add(url)
            network, handle = social.classify(url)
            out.append(
                {
                    "network": network,
                    "handle": handle,
                    "url": url,
                    "title": hit["title"],
                    "snippet": hit["snippet"],
                    "query": query,
                    # Ссылка ведёт прямо в профиль — можно проверять сразу.
                    "is_profile": bool(network),
                }
            )
    return out
