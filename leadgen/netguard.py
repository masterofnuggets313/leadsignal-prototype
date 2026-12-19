"""Куда агенту и обычному пайплайну можно ходить в сеть.

Зачем отдельный модуль. Адрес страницы выбирает не человек, а модель — значит
она может выбрать `http://127.0.0.1:8000/api/leads` (наш же интерфейс),
`http://169.254.169.254/latest/meta-data/` (метаданные облака) или
`http://10.0.0.5/` (внутренняя сеть). Проверка живёт отдельно от агента,
потому что ходит в сеть не только он: тот же `http_get` используют краулер
сайтов, проверка почт и архив.

Три уровня, и все три нужны:

1. **Схема и хост.** Только `http`/`https`, без учётных данных в адресе, без
   `localhost` и `.local`.
2. **Резолв.** Имя резолвится, и каждый полученный адрес проверяется на
   приватность. Проверять строку бесполезно: `internal.corp` выглядит как
   обычный домен.
3. **Редиректы.** Проверка начального адреса ничего не гарантирует, если
   дальше идёт `302 → http://127.0.0.1/`. Поэтому редиректы разворачиваются
   вручную, и каждый переход проверяется заново.

Что здесь честно не решено. DNS rebinding: между нашей проверкой и соединением
`requests` резолвит имя ещё раз, и ответ может отличаться. Полностью это
лечится только привязкой к IP при соединении, а это ломает проверку
сертификата. Риск снижен (проверка на каждом хопе), но не устранён — при
размещении на сервере с доступом к внутренней сети агента надо запускать в
отдельном сетевом namespace или за egress-прокси.
"""
from __future__ import annotations

import ipaddress
import logging
import socket
import threading
import time
from urllib.parse import urljoin, urlparse

log = logging.getLogger(__name__)

MAX_HOPS = 5
DNS_TTL = 300
DNS_CACHE_MAX = 1000
_dns_cache: dict[str, tuple[float, bool, str]] = {}
_dns_lock = threading.Lock()


def _private(ip: ipaddress._BaseAddress) -> bool:
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def check_url(url: str) -> tuple[bool, str]:
    """Можно ли идти по этому адресу. Возвращает (можно, причина отказа)."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https"):
        return False, "только http/https"
    host = (parsed.hostname or "").lower()
    if not host:
        return False, "в адресе нет хоста"
    if "@" in parsed.netloc:
        return False, "учётные данные в адресе запрещены"
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
        return False, "локальный хост"

    try:
        ip = ipaddress.ip_address(host)
        return (False, f"внутренний адрес {ip}") if _private(ip) else (True, "")
    except ValueError:
        pass

    with _dns_lock:
        cached = _dns_cache.get(host)
        if cached is not None and time.time() - cached[0] < DNS_TTL:
            return cached[1], cached[2]
    if True:
        try:
            infos = socket.getaddrinfo(host, None)
        except socket.gaierror:
            return False, "хост не резолвится"
        bad = ""
        for info in infos:
            try:
                ip = ipaddress.ip_address(info[4][0])
            except ValueError:
                continue
            if _private(ip):
                bad = f"ведёт на внутренний адрес {ip}"
                break
        with _dns_lock:
            if len(_dns_cache) >= DNS_CACHE_MAX:
                _dns_cache.clear()
            _dns_cache[host] = (time.time(), not bad, bad)
        return not bad, bad
    return False, "хост не резолвится"


def safe_get(url: str, timeout: int = 12, headers: dict | None = None,
             max_hops: int = MAX_HOPS):
    """GET с проверкой каждого редиректа.

    Возвращает `requests.Response` или None. Ошибки сети — это None, а не
    исключение: вызывающий код и так умеет жить без страницы.
    """
    import requests

    current = url
    for hop in range(max_hops + 1):
        ok, why = check_url(current)
        if not ok:
            log.warning("адрес %s отклонён: %s", current[:80], why)
            return None
        try:
            resp = requests.get(
                current,
                timeout=timeout,
                headers=headers or {},
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            log.info("GET %s не удался: %s", current[:80], exc)
            return None

        if resp.is_redirect and resp.headers.get("location"):
            nxt = urljoin(current, resp.headers["location"])
            log.info("редирект %s → %s", current[:60], nxt[:60])
            current = nxt
            continue
        return resp

    log.warning("слишком много редиректов: %s", url[:80])
    return None
