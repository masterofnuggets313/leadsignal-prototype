"""Веб-поиск: единственный способ найти профиль, не имея доступа к API сети.

Зачем отдельный модуль. У VK, Telegram и TenChat нет открытого поиска людей:
профиль по известному адресу читается, а найти адрес по ФИО — нечем.
Остаётся поисковик, и запрос там формулируется как у человека:
`"Иванов Иван" "Компания"` или `"Иванов Иван" site:vk.com`.

Почему два бэкенда. DuckDuckGo Lite отдаёт обычный HTML по POST, без
JavaScript и без ключа, и уважает кавычки: по `"Шуляк Сергей Александрович"
"DSM Group"` приходят страницы именно про этого человека. Но DDG режет по IP:
после ~6 запросов отдаёт капчу, и с датацентра не работает вообще. Один
бэкенд — это единственная точка отказа на весь инструмент: поиск нужен и
чтобы найти домен, и чтобы найти профиль.

Поэтому Bing вторым. Он отдаёт результаты без ключа и без капчи там, где DDG
уже закрылся (проверено: с адреса, которому DDG показывает капчу, Bing
отдаёт 10 результатов). Ссылки Bing заворачивает в свой редирект
`bing.com/ck/a?...&u=a1<base64>` — адрес разворачивается в `unwrap_bing`,
иначе в базу попадут ссылки на Bing, а не на компанию.

Граница честно. `available()` действительно делает пробный запрос и
запоминает, какой бэкенд ответил, а не возвращает `True` из оптимизма.

Что модуль НЕ делает. Он не выдаёт результат поиска за контакт. Найденная
ссылка — кандидат; подтверждает её только чтение профиля
(`social.confirm_profile`), где должны найтись и человек, и компания.
"""
from __future__ import annotations

import base64
import html as html_module
import logging
import re
import time
from urllib.parse import parse_qs, urlparse

import requests

log = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 LeadgenPrototype/0.1"
)

DDG_LITE = "https://lite.duckduckgo.com/lite/"
BING = "https://www.bing.com/search"

# Признак капчи: текст, который DDG показывает вместо выдачи.
_CAPTCHA = "complete the following challenge"

# Пауза между запросами: чаще — и капча приходит раньше.
_MIN_INTERVAL = 2.0
_last_call = 0.0

_CACHE: dict[str, list[dict]] = {}
_state: dict = {"checked": False, "ok": False, "reason": "", "backend": ""}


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


def unwrap_bing(url: str) -> str:
    """Развернуть редирект Bing в настоящий адрес.

    Bing заворачивает выдачу в `bing.com/ck/a?...&u=a1<base64url>`. Если этого
    не сделать, в базу пойдут ссылки на Bing, а не на компанию, и проверка
    профиля будет читать страницу поисковика.
    """
    if "bing.com/ck/a" not in (url or ""):
        return url
    raw = (parse_qs(urlparse(url).query).get("u") or [""])[0]
    if not raw.startswith("a1"):
        return url
    payload = raw[2:]
    payload += "=" * (-len(payload) % 4)
    try:
        return base64.urlsafe_b64decode(payload).decode("utf-8", "replace")
    except (ValueError, UnicodeDecodeError):
        return url


def parse_bing(html: str) -> list[dict]:
    """Разобрать выдачу Bing. Чистая функция — её и проверяют тесты."""
    from bs4 import BeautifulSoup

    if not html:
        return []
    soup = BeautifulSoup(html, "html.parser")
    results: list[dict] = []
    for item in soup.select("li.b_algo"):
        anchor = item.select_one("h2 a")
        if not anchor or not anchor.get("href"):
            continue
        url = unwrap_bing(anchor["href"])
        if not url.startswith("http"):
            continue
        snippet_tag = item.select_one("p") or item.select_one(".b_caption")
        results.append(
            {
                "url": url,
                "title": re.sub(r"\s+", " ", anchor.get_text(" ", strip=True)),
                "snippet": re.sub(
                    r"\s+", " ", snippet_tag.get_text(" ", strip=True) if snippet_tag else ""
                ),
            }
        )
    return results


def parse_bing_rss(xml: str) -> list[dict]:
    """Разобрать RSS-выдачу Bing. Чистая функция — её и проверяют тесты."""
    if not xml:
        return []
    results: list[dict] = []
    for block in re.findall(r"<item>(.*?)</item>", xml, re.S):
        title = re.search(r"<title>(.*?)</title>", block, re.S)
        link = re.search(r"<link>(.*?)</link>", block, re.S)
        desc = re.search(r"<description>(.*?)</description>", block, re.S)
        if not link:
            continue
        results.append(
            {
                "url": html_module.unescape(link.group(1)).strip(),
                "title": html_module.unescape(re.sub(r"<[^>]+>", "", title.group(1))).strip()
                if title
                else "",
                "snippet": html_module.unescape(re.sub(r"<[^>]+>", "", desc.group(1))).strip()
                if desc
                else "",
            }
        )
    return results


def _ddg(query: str, limit: int, timeout: int) -> tuple[list[dict], str]:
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
        log.info("ddg недоступен: %s", exc)
        return [], f"сеть недоступна ({type(exc).__name__})"

    body = resp.text or ""
    if _CAPTCHA in body.lower():
        log.info("ddg отдал капчу")
        return [], "ddg требует капчу (лимит по IP)"
    if resp.status_code != 200:
        return [], f"ddg ответил {resp.status_code}"
    return parse(body), ""


def _bing(query: str, limit: int, timeout: int) -> tuple[list[dict], str]:
    """Bing через RSS: `format=rss` отдаёт структурированную выдачу без вёрстки."""
    _throttle()
    try:
        resp = requests.get(
            BING,
            params={"q": query, "format": "rss", "setlang": "ru"},
            headers={"User-Agent": USER_AGENT, "Accept-Language": "ru,en;q=0.8"},
            timeout=timeout,
        )
    except requests.RequestException as exc:
        log.info("bing недоступен: %s", exc)
        return [], f"сеть недоступна ({type(exc).__name__})"

    if resp.status_code != 200:
        return [], f"bing ответил {resp.status_code}"
    return parse_bing_rss(resp.text or ""), ""


# Слова, которые есть в половине запросов и ничего не доказывают.
_STOP = {
    "официальный", "официальная", "сайт", "компания", "компании", "компанию",
    "информация", "адрес", "телефон", "отзывы", "the", "and", "www", "http", "https",
}


def _stems(query: str) -> set[str]:
    """Основы слов запроса. Морфологию не разбираем: пяти букв хватает.

    «недвижимость» → «недви», «недвижимости» → «недви» — совпадут.
    """
    stems: set[str] = set()
    for word in re.findall(r"[a-zA-Zа-яА-ЯёЁ]{5,}", (query or "").lower()):
        if word in _STOP:
            continue
        stems.add(word[:5])
    return stems


def relevant(hits: list[dict], query: str) -> list[dict]:
    """Отбросить выдачу, которая не про запрос.

    Зачем. Bing на запрос про компанию иногда отдаёт случайно популярное:
    на «HomeLiga недвижимость» пришли шаблоны для устного собеседования по
    русскому. Пустая выдача честнее: она говорит «не нашлось». А мусорная
    попадёт в базу как лид, и клиент получит чужой сайт в графе «контакты».
    """
    stems = _stems(query)
    if not stems:
        return hits
    kept = []
    for hit in hits:
        haystack = " ".join(
            [hit.get("url", ""), hit.get("title", ""), hit.get("snippet", "")]
        ).lower()
        if any(stem in haystack for stem in stems):
            kept.append(hit)
    return kept


# Порядок важен: DDG точнее держит кавычки, поэтому он первый.
_BACKENDS = (("ddg", _ddg), ("bing", _bing))


def search(query: str, limit: int = 10, timeout: int = 15) -> list[dict]:
    """Найти в вебе. Пустой список — не «ничего нет», а «не нашлось/не пустили».

    Бэкенды перебираются по очереди: один закрылся по IP — работает другой.
    Причина последней неудачи остаётся в `available()`, чтобы отчёт не врал
    «ничего не найдено», когда на самом деле «не пустили».
    """
    query = (query or "").strip()
    if not query:
        return []
    if query in _CACHE:
        return _CACHE[query][:limit]

    reason = "нет доступных бэкендов"
    for name, backend in _BACKENDS:
        hits, why = backend(query, limit, timeout)
        if hits:
            hits = relevant(hits, query)
            if hits:
                _state.update(checked=True, ok=True, reason="", backend=name)
                _CACHE[query] = hits
                return hits[:limit]
            reason = f"{name}: выдача не по запросу"
            log.warning("выдача %s не относится к запросу %r — отброшена", name, query[:40])
            continue
        reason = why or reason

    _state.update(checked=True, ok=False, reason=reason)
    log.warning("поиск не дал результатов: %s", reason)
    return []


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
