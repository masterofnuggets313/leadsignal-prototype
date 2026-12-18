"""Headless-браузер: забрать HTML оттуда, где `requests` не проходит.

Зачем. Часть сайтов из выборки отдаёт пустую страницу: либо это SPA, который
рисуется в браузере, либо сайт закрывается от ботов по заголовкам. `requests`
там бессилен — нужен настоящий браузер.

Как устроено. Браузер запускается один раз на прогон и переиспользуется:
старт Chromium стоит около секунды, и делать это на каждую компанию расточительно.
Картинки, шрифты и медиа не грузятся — нам нужен текст и ссылки, а не вёрстка.

Границы честно:
- Cloudflare с проверкой браузера и капчей так не обходится. Если сайт
  требует интерактивного прохождения — мы получим заглушку, и это будет видно.
- Медленные сайты отваливаются по таймауту и возвращают None, а не пустоту.
"""
from __future__ import annotations

import logging
import threading

log = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 LeadgenPrototype/0.1"
)

# Тяжёлые ресурсы: для разбора контактов не нужны, а грузятся долго.
# Стили и шрифты НЕ блокируем: JS-челленджи (Qrator, DDoS-Guard) иногда
# без них не проходят, а страница остаётся пустой.
_BLOCKED_TYPES = {"image", "media"}

# Синхронный Playwright привязан к потоку, который его создал. При
# параллельных воркерах у каждого потока свой браузер, поэтому состояние —
# thread-local, а реестр всех состояний нужен close(): иначе браузеры
# потоков-воркеров остались бы висеть после прогона.
_tls = threading.local()
_all_states: list[dict] = []
_all_lock = threading.Lock()


def _state() -> dict:
    state = getattr(_tls, "state", None)
    if state is None:
        state = {"playwright": None, "browser": None, "context": None, "failed": False}
        _tls.state = state
        with _all_lock:
            _all_states.append(state)
    return state


def _ensure_browser():
    """Лениво поднять браузер. None, если Playwright недоступен."""
    state = _state()
    if state["browser"] is not None:
        return state["browser"]
    if state["failed"]:
        return None

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        log.warning("playwright не установлен — headless-проход недоступен")
        state["failed"] = True
        return None

    try:
        pw = sync_playwright().start()
        browser = pw.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"],
        )
        context = browser.new_context(
            user_agent=USER_AGENT,
            locale="ru-RU",
            viewport={"width": 1366, "height": 900},
        )
        context.route("**/*", _route_handler)
        state.update(playwright=pw, browser=browser, context=context)
        return browser
    except Exception as exc:  # noqa: BLE001 — браузер может не запуститься по многим причинам
        log.warning("браузер не запустился: %s", exc)
        state["failed"] = True
        return None


def _route_handler(route) -> None:
    """Проверить адрес запроса ДО того, как браузер в него сходит.

    Проверка конечного URL после page.goto() не спасает: к этому моменту
    браузер уже мог обратиться к 127.0.0.1 или 169.254.169.254. Поэтому
    каждый запрос (документ, скрипт, XHR, редирект) проходит netguard.
    """
    request = route.request
    try:
        if request.resource_type in _BLOCKED_TYPES:
            return route.abort()
        url = request.url or ""
        if url.startswith(("data:", "blob:", "about:", "chrome:")):
            return route.continue_()
        from .netguard import check_url

        allowed, why = check_url(url)
        if not allowed:
            log.warning("запрос остановлен: %s — %s", url[:80], why)
            return route.abort()
        return route.continue_()
    except Exception:  # noqa: BLE001 — при сбое проверки запрос не пускаем
        return route.abort()


def available() -> bool:
    return _ensure_browser() is not None


def render(url: str, timeout_ms: int = 20000, wait_ms: int = 8000) -> str | None:
    """Отрисовать страницу и вернуть HTML. None — не получилось.

    Ждём не «тишины в сети», а появления текста: антибот-челленджи
    (Qrator, DDoS-Guard) сначала отдают пустой документ и только потом
    подставляют настоящую страницу.
    """
    if _ensure_browser() is None:
        return None

    page = None
    try:
        page = _state()["context"].new_page()
        page.goto(url, timeout=timeout_ms, wait_until="domcontentloaded")

        # Браузер ходит по редиректам сам, поэтому проверять надо не тот адрес,
        # что дали, а тот, где оказались. Иначе `302 → http://127.0.0.1:8000/`
        # отрисуется и вернётся как обычная страница.
        from .netguard import check_url

        allowed, why = check_url(page.url)
        if not allowed:
            log.warning("render остановлен на %s: %s", page.url[:80], why)
            return None

        deadline = wait_ms
        while deadline > 0:
            try:
                size = page.evaluate(
                    "() => document.body ? document.body.innerText.length : 0"
                )
            except Exception:  # noqa: BLE001 — навигация могла сменить документ
                size = 0
            if size and size > 200:
                break
            page.wait_for_timeout(500)
            deadline -= 500

        return page.content()
    except Exception as exc:  # noqa: BLE001
        log.info("render %s не удался: %s", url, str(exc)[:120])
        return None
    finally:
        if page is not None:
            try:
                page.close()
            except Exception:  # noqa: BLE001
                pass


def close() -> None:
    """Закрыть браузеры всех потоков. Вызывать в конце прогона, иначе останутся процессы."""
    with _all_lock:
        states = list(_all_states)
        _all_states.clear()
    for state in states:
        for key in ("context", "browser"):
            obj = state.get(key)
            if obj is not None:
                try:
                    obj.close()
                except Exception:  # noqa: BLE001
                    pass
                state[key] = None
        pw = state.get("playwright")
        if pw is not None:
            try:
                pw.stop()
            except Exception:  # noqa: BLE001
                pass
            state["playwright"] = None
