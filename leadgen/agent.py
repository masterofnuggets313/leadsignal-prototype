"""Агент-детектив: модель решает, куда смотреть дальше.

Чем это отличается от арбитра. Арбитр (`leadgen/arbiter.py`) получает готовый
бандл и выносит вердикт: он не может пойти и посмотреть. Пайплайн при этом —
жёсткий сценарий: главная страница → до четырёх ссылок по списку слов
(«команда», «о нас») → разбор карточек → ЕГРЮЛ. Если нужная страница не
залинкована с главной, лежит в PDF, отдаётся только браузеру или компании
вообще нет домена — сценарий заканчивается пустой карточкой. Умнее модель
здесь ничего не меняет: она не делает ни одного хода.

Здесь модель делает ходы. У неё меню из функций, которые уже есть в проекте
(`fetch`, `render`, `search`, `find_profiles`, `check_handle`) плюс `archive`.
Она видит результат предыдущего шага и выбирает следующий. Это и есть переход
от скрипта к поиску.

Три ограничителя, без которых это небезопасно:

1. **Бюджет.** Шаги, скачивания и секунды ограничены сверху. Агент не может
   «подумать ещё немного» за деньги клиента.
2. **Сеть — только наружу.** URL выбирает модель, значит она может выбрать
   `http://127.0.0.1:8000/api/...` — то есть наш же веб-интерфейс, базу или
   облачные метаданные. Каждый адрес проверяется: схема, резолв, приватные
   и служебные диапазоны. Это не паранойя, это единственный способ пустить
   модель в сеть.
3. **Доказательность.** Раньше ссылаться можно было только на URL из бандла.
   Теперь — только на URL, который агент **сам скачал в этом сеансе**. Журнал
   шагов и есть список разрешённых ссылок. Плюс контакт обязан буквально
   встречаться в тексте скачанной страницы: выдуманный `@ivan_petrov` не
   пройдёт проверку, даже если модель уверена.

Модель подключается снаружи и одна: `Model.next_action`. Ничего другого
проект от неё не требует.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

log = logging.getLogger(__name__)

# Сколько текста страницы видит модель. Больше — дороже и хуже: модель тонет
# в подвале и меню, а нужная строка всё равно в первых экранах.
MAX_TEXT = 4000
MAX_RESULTS = 8
# Один и тот же адрес не скачиваем дважды за сеанс: это и экономия, и защита
# от цикла «fetch → не понравилось → fetch того же».
MAX_REDIRECT_NOTE = "повторное скачивание запрещено, адрес уже в журнале"


# --------------------------------------------------------------------------
# Сеть: что агенту можно
# --------------------------------------------------------------------------

# Проверка адреса живёт в `netguard`, потому что в сеть ходит не только агент:
# тот же `http_get` используют краулер сайтов и проверка почт. Здесь — только
# реэкспорт, чтобы у агента была одна точка вызова.
from .netguard import check_url  # noqa: E402,F401  (реэкспорт для тестов и драйвера)
from . import phones  # noqa: E402


# --------------------------------------------------------------------------
# Журнал: что агент реально видел
# --------------------------------------------------------------------------


@dataclass
class Step:
    """Один ход агента: что попросил, что получил."""

    n: int
    tool: str
    args: dict
    ok: bool
    note: str = ""
    url: str = ""
    text: str = ""
    links: list[dict] = field(default_factory=list)
    seconds: float = 0.0

    def as_view(self) -> dict:
        return {
            "n": self.n,
            "tool": self.tool,
            "args": self.args,
            "ok": self.ok,
            "note": self.note,
            "url": self.url,
            "text": self.text[:2000],
            "links": self.links[:MAX_RESULTS],
        }


class Ledger:
    """Журнал сеанса. Он же — список URL, на которые разрешено ссылаться.

    Два разных множества, и путать их нельзя:
    - `_opened` — страницы, которые агент действительно скачал. Только они
      дают право на цитату и только они считаются «уже смотрел»;
    - `_links` — ссылки из выдачи поиска. Это наводки, а не доказательства:
      страницу по ним никто не открывал, и текст её неизвестен.
    """

    def __init__(self) -> None:
        self.steps: list[Step] = []
        self._opened: set[str] = set()
        self._links: set[str] = set()
        self._texts: dict[str, str] = {}

    def add(self, step: Step) -> None:
        self.steps.append(step)
        if step.url:
            self._opened.add(step.url)
            if step.text:
                self._texts[step.url] = step.text
        for link in step.links:
            if link.get("url"):
                self._links.add(link["url"])

    def urls(self) -> set[str]:
        """Адреса, на которые разрешено ссылаться: только скачанные."""
        return set(self._opened)

    def seen(self, url: str) -> bool:
        """Скачивали ли уже. Наводка из поиска — это не «смотрел»."""
        return url in self._opened

    def known(self, url: str) -> bool:
        """Встречался ли адрес хоть где-то: в журнале или в выдаче."""
        return url in self._opened or url in self._links

    def text_for(self, url: str) -> str:
        return self._texts.get(url, "")

    def contains(self, value: str) -> str | None:
        """Адрес страницы, в тексте которой буквально встречается `value`.

        Это проверка на выдумку контакта: канал, которого нет ни в одном
        скачанном документе, существовать не может — даже если модель в нём
        уверена.

        Телефон сравнивается по цифрам, а не по строке. Модель приводит номер
        к нормальному виду (`8 495 123 45 67`), на странице он записан иначе
        (`+7 (495) 123 45 67`), и построчное сравнение отвергало верную
        находку как выдумку.
        """
        needle = (value or "").strip().lstrip("@").lower()
        if len(needle) < 3:
            return None

        if phones.looks_like_phone(needle):
            for url, text in self._texts.items():
                for found in phones.extract_any(text):
                    if phones.same_number(found, needle):
                        return url
            return None

        for url, text in self._texts.items():
            if needle in text.lower():
                return url
        return None

    def to_json(self) -> list[dict]:
        return [
            {
                "n": s.n,
                "tool": s.tool,
                "args": s.args,
                "ok": s.ok,
                "note": s.note,
                "url": s.url,
                "seconds": round(s.seconds, 2),
            }
            for s in self.steps
        ]


# --------------------------------------------------------------------------
# Инструменты
# --------------------------------------------------------------------------


def _readable(html: str) -> str:
    """HTML → текст. Модели нужен текст, а не вёрстка: она платит за токены."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html or "", "html.parser")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    text = soup.get_text("\n", strip=True)
    text = re.sub(r"\n{2,}", "\n", text)
    return text[:MAX_TEXT]


# Признаки того, что страница не открылась, а отказала. Проверено на живых
# сайтах: браузер честно отрисовывает заглушку, и по длине текста её не
# отличить от короткой настоящей страницы. Например, hoff.ru отдаёт 440
# символов «403 Error. Forbidden. Доступ к сайту запрещён. Выключите VPN».
_BLOCKED_MARKERS = (
    "403 error", "403 forbidden", "access denied", "access to this page has been denied",
    "доступ запрещ", "доступ к сайту", "заблокирован", "выключите vpn",
    "checking your browser", "just a moment", "enable javascript",
    "включите javascript", "captcha", "капча", "не робот",
    "ddos-guard", "qrator", "cloudflare", "incapsula",
)


def looks_blocked(text: str) -> str:
    """Похоже ли это на отказ, а не на страницу. Возвращает признак или ''.

    Признак ищется только в коротком тексте. Это важно: «Protected by
    Cloudflare» в подвале настоящего сайта — обычное дело, и по слову
    «cloudflare» блокировку объявлять нельзя. Заглушка же всегда короткая:
    в ней нет ничего, кроме отказа.
    """
    low = (text or "").lower()
    if len(low) > 1200:
        return ""
    for marker in _BLOCKED_MARKERS:
        if marker in low:
            return marker
    return ""


@dataclass
class Tool:
    name: str
    description: str
    params: dict
    run: Callable[..., dict]

    def as_menu(self) -> dict:
        return {"name": self.name, "description": self.description, "params": self.params}


_EMAIL_RE = re.compile(r"[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}", re.I)
_BAD_EMAIL_SUFFIX = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")


def _page_contacts(html: str) -> list[str]:
    """Контакты, которые есть только в разметке: `mailto:`, `tel:`, `t.me/`.

    В тексте страницы их не видно — адрес почты живёт в атрибуте ссылки.
    Без этого шага агент читает страницу с командой и не замечает, что под
    каждой фамилией стоит готовая почта.
    """
    found: list[str] = []

    for email in sorted(set(_EMAIL_RE.findall(html or ""))):
        low = email.lower()
        if low.endswith(_BAD_EMAIL_SUFFIX) or low.startswith(("u003", "2x")):
            continue
        found.append(f"email: {low}")

    for tel in sorted(set(re.findall(r"tel:([+0-9()\-\s]{7,})", html or ""))):
        digits = re.sub(r"\D", "", tel)
        if len(digits) >= 10:
            found.append(f"телефон: {tel.strip()}")

    for handle in sorted(set(re.findall(r"t\.me/([A-Za-z0-9_]{4,32})", html or ""))):
        found.append(f"telegram: @{handle}")

    return found


def _page_links(html: str, base_url: str, limit: int = 15) -> list[dict]:
    """Внутренние ссылки страницы: по ним агент идёт дальше.

    Без них агент угадывает адреса (`/team`, `/about`) вслепую. Со ссылками
    он видит навигацию сайта — то же, что видит человек.
    """
    from urllib.parse import urljoin, urlparse

    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html or "", "html.parser")
    host = urlparse(base_url).netloc
    out: list[dict] = []
    seen: set[str] = set()
    for anchor in soup.find_all("a", href=True):
        href = anchor["href"].strip()
        if href.startswith(("mailto:", "tel:", "#", "javascript:")):
            continue
        full = urljoin(base_url, href)
        if urlparse(full).netloc != host or full in seen:
            continue
        seen.add(full)
        out.append({"url": full, "title": anchor.get_text(" ", strip=True)[:60]})
        if len(out) >= limit:
            break
    return out


def tool_fetch(url: str) -> dict:
    """Обычный GET. Дёшево. Не отдаёт ничего — значит нужен render."""
    from .sources import fetch

    page = fetch(url, timeout=12, allow_render=False)
    if page is None:
        return {"ok": False, "note": "страница не открылась", "url": url}
    text = _readable(page.text)
    if not page.ok:
        return {
            "ok": False,
            "note": f"ответ {page.status_code}, текста {len(page.text)} символов — вероятно, защита от ботов или SPA",
            "url": url,
            "text": text[:600],
        }
    blocked = looks_blocked(text)
    if blocked:
        # Отказ отдаётся с кодом 200: по коду не отличить, по тексту — можно.
        return {
            "ok": False,
            "note": f"страница-заглушка вместо содержимого (признак: {blocked}). Это блокировка, не отсутствие данных",
            "url": url,
            "text": text[:600],
        }
    contacts = _page_contacts(page.text)
    if contacts:
        text = text + "\n\n--- контакты в разметке страницы ---\n" + "\n".join(contacts)
    return {"ok": True, "note": f"{page.status_code}, {len(page.text)} символов", "url": url,
            "text": text, "links": _page_links(page.text, url)}


def tool_render(url: str) -> dict:
    """Headless-браузер. Дорого (секунды), но проходит JS и часть челленджей."""
    from . import browser

    if not browser.available():
        return {"ok": False, "note": "браузер недоступен в этом окружении", "url": url}
    html = browser.render(url)
    if not html:
        return {"ok": False, "note": "браузер не отдал страницу", "url": url}
    text = _readable(html)
    if len(text) < 200:
        return {"ok": False, "note": f"после отрисовки {len(text)} символов — заглушка", "url": url,
                "text": text}
    blocked = looks_blocked(text)
    if blocked:
        return {
            "ok": False,
            "note": f"отрисовалось, но это отказ (признак: {blocked}). Браузер тут не помогает: "
                    f"блокировка по IP, а не по исполнению JS",
            "url": url,
            "text": text[:600],
        }
    return {"ok": True, "note": f"отрисовано, {len(text)} символов", "url": url, "text": text}


def tool_search(query: str) -> dict:
    """Веб-поиск. Пустой ответ чаще значит «не пустили», а не «нет такого»."""
    from . import websearch

    hits = websearch.search(query, limit=MAX_RESULTS)
    if not hits:
        ok, reason = websearch.available()
        return {"ok": False, "note": f"поиск не дал результатов: {reason or 'пусто'}", "url": ""}
    return {
        "ok": True,
        "note": f"{len(hits)} результатов",
        "url": "",
        "links": [{"url": h["url"], "title": h["title"][:120], "snippet": h["snippet"][:200]}
                  for h in hits],
        "text": "\n".join(f"{h['url']} — {h['title']}" for h in hits),
    }


def tool_find_profiles(full_name: str, company_name: str = "", domain: str = "") -> dict:
    """Искать профили человека. Возвращает кандидатов, ни один не подтверждён."""
    from . import websearch

    found = websearch.find_profiles(full_name, company_name, domain, max_queries=2)
    if not found:
        return {"ok": False, "note": "профилей не нашлось", "url": ""}
    return {
        "ok": True,
        "note": f"{len(found)} кандидатов",
        "url": "",
        "links": [{"url": f["url"], "title": f["title"][:120], "network": f["network"],
                   "handle": f["handle"]} for f in found[:MAX_RESULTS]],
        "text": "\n".join(f"{f['url']} — {f['network']}:{f['handle']} {f['title'][:80]}"
                          for f in found[:MAX_RESULTS]),
    }


def tool_check_handle(username: str) -> dict:
    """Проверить телеграм-хендл по t.me. Отвечает «нет» только при 404."""
    from .telegram import check_handle

    strength, note, title = check_handle(username)
    return {
        "ok": strength > 0,
        "note": f"сила {strength}: {note}",
        "url": f"https://t.me/{username.lstrip('@')}",
        "text": title,
    }


def tool_archive(url: str) -> dict:
    """Веб-архив: последняя сохранённая копия. Для страниц, которых уже нет."""
    import requests

    try:
        resp = requests.get(
            "https://archive.org/wayback/available",
            params={"url": url},
            timeout=12,
            headers={"User-Agent": "LeadgenPrototype/0.1"},
        )
        data = resp.json()
    except (requests.RequestException, ValueError) as exc:
        return {"ok": False, "note": f"архив недоступен: {type(exc).__name__}", "url": ""}

    snapshot = (data.get("archived_snapshots") or {}).get("closest") or {}
    if not snapshot.get("available"):
        return {"ok": False, "note": "копии в архиве нет", "url": ""}

    snapshot_url = snapshot.get("url", "")
    ok, reason = check_url(snapshot_url)
    if not ok:
        return {"ok": False, "note": f"адрес копии отклонён: {reason}", "url": ""}

    page = tool_fetch(snapshot_url)
    page["note"] = f"копия от {snapshot.get('timestamp', '?')}: {page['note']}"
    return page


def build_tools() -> dict[str, Tool]:
    """Меню агента. Ровно те функции, что уже есть в проекте, плюс архив."""
    tools = [
        Tool(
            "search",
            "Веб-поиск. Первый ход, когда домен неизвестен или нужной страницы не видно на сайте.",
            {"query": "строка запроса"},
            tool_search,
        ),
        Tool(
            "fetch",
            "Скачать страницу обычным GET и получить текст. Дёшево. Если ответ пустой — пробуй render.",
            {"url": "полный адрес http(s)"},
            tool_fetch,
        ),
        Tool(
            "render",
            "Открыть страницу в headless-браузере. Дорого (секунды). Нужен для SPA и JS-навигации.",
            {"url": "полный адрес http(s)"},
            tool_render,
        ),
        Tool(
            "find_profiles",
            "Искать профили человека в соцсетях по ФИО и компании.",
            {"full_name": "ФИО", "company_name": "название компании", "domain": "домен"},
            tool_find_profiles,
        ),
        Tool(
            "check_handle",
            "Проверить, существует ли телеграм-хендл (t.me).",
            {"username": "хендл без @"},
            tool_check_handle,
        ),
        Tool(
            "archive",
            "Веб-архив: копия страницы, которой уже нет на сайте.",
            {"url": "адрес, который нужно найти в архиве"},
            tool_archive,
        ),
    ]
    return {tool.name: tool for tool in tools}


# --------------------------------------------------------------------------
# Бюджет
# --------------------------------------------------------------------------


@dataclass
class Budget:
    """Сколько агент имеет права потратить на одну компанию."""

    max_steps: int = 12
    max_fetches: int = 8
    max_seconds: float = 180.0

    def __post_init__(self) -> None:
        self.steps_used = 0
        self.fetches_used = 0
        self.started = time.monotonic()

    def allow(self, tool: str) -> tuple[bool, str]:
        if self.steps_used >= self.max_steps:
            return False, f"бюджет шагов исчерпан ({self.max_steps})"
        if time.monotonic() - self.started > self.max_seconds:
            return False, f"бюджет времени исчерпан ({self.max_seconds:.0f} с)"
        if tool in {"fetch", "render", "archive"} and self.fetches_used >= self.max_fetches:
            return False, f"бюджет скачиваний исчерпан ({self.max_fetches})"
        return True, ""

    def spend(self, tool: str) -> None:
        self.steps_used += 1
        if tool in {"fetch", "render", "archive"}:
            self.fetches_used += 1

    def view(self) -> dict:
        return {
            "steps_left": max(0, self.max_steps - self.steps_used),
            "fetches_left": max(0, self.max_fetches - self.fetches_used),
            "seconds_left": max(0, int(self.max_seconds - (time.monotonic() - self.started))),
        }


# --------------------------------------------------------------------------
# Модель
# --------------------------------------------------------------------------


class Model(Protocol):
    """Единственная точка подключения модели."""

    def next_action(self, view: dict) -> dict:
        """Вернуть {"tool": имя, "args": {...}} или {"final": {...}}."""
        ...


SYSTEM_PROMPT = """Ты — детектив в системе лидогенерации. На входе компания и её \
известные данные. Твоя задача — найти конкретного человека, которому имеет смысл \
написать холодное письмо, и подтверждённый канал связи с ним.

Ты работаешь ходами. На каждом ходу выбери ОДИН инструмент и аргументы к нему. \
После каждого хода ты видишь результат и решаешь, что делать дальше.

Стратегия, которая работает:
1. Нет домена — сначала search, чтобы его найти. Не угадывай домен по названию.
2. Домен есть, но на главной нет команды — пробуй типовые адреса: /team, /about, \
/company/team, /ru/team, /contacts, /o-nas. Пробуй sitemap.xml и robots.txt: там \
перечислены все страницы, включая те, что не залинкованы.
3. Страница пустая или ответ 403/456 — render. Если и там заглушка, это защита \
от ботов: не пытайся её обходить, иди другим путём.
4. Страница исчезла (404) — archive: возможно, команда была раньше.
5. Нашёл ФИО — ищи канал: find_profiles, затем check_handle для телеграма. \
Почту бери только ту, что опубликована на странице компании.
6. Останавливайся, когда есть человек и канал, подтверждённый двумя источниками. \
Лишние ходы стоят денег.

Жёсткие правила:
1. Не выдумывай людей, адреса, телефоны и хендлы. Если не нашёл — так и скажи.
2. Не ссылайся на страницы, которые не открывал в этом сеансе.
3. Капчу, логин и платные барьеры не обходи. Это не «сложно», это запрещено.
4. Если компания — агентство, агрегатор или у неё сотни вакансий, это плохой лид. \
Скажи это прямо и остановись.

Когда закончил — верни final с найденным."""

FINAL_SHAPE = """Формат final:
{"final": {
  "verdict": "yes" | "unknown" | "no",
  "person": {"full_name": "", "role": ""} | null,
  "channel": {"kind": "telegram|email|vk|...", "value": ""} | null,
  "source_url": "<адрес страницы, где это видно>",
  "confidence": 0.0-1.0,
  "reasoning": "2-4 предложения по-русски",
  "stop_reason": "почему остановился"
}}"""


class OpenAICompatModel:
    """Модель за OpenAI-совместимым API (DeepSeek, vLLM, Together, локальный сервер).

    Контракт один: на вход сообщения и меню инструментов, на выход — один JSON.
    Формат `tools` намеренно не используется: разные провайдеры расходятся в
    деталях, а строгий JSON в ответе разбирается одинаково везде.
    """

    def __init__(self, base_url: str, api_key: str, model: str, timeout: int = 90):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    def next_action(self, view: dict) -> dict:
        import requests

        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": render_view(view)},
            ],
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
        }
        resp = requests.post(
            f"{self.base_url}/chat/completions",
            json=payload,
            headers={"Authorization": f"Bearer {self.api_key}"},
            timeout=self.timeout,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        return parse_action(content)


def render_view(view: dict) -> str:
    """Состояние сеанса → текст для модели. Компактно: она платит за токены."""
    company = view.get("company", {})
    lines = [
        "Компания:",
        json.dumps(company, ensure_ascii=False, indent=2),
        "",
        "Инструменты:",
        json.dumps(view.get("tools", []), ensure_ascii=False, indent=2),
        "",
        f"Осталось: {json.dumps(view.get('budget', {}), ensure_ascii=False)}",
        "",
        "Что уже сделано:",
    ]
    steps = view.get("steps", [])
    if not steps:
        lines.append("(пока ничего)")
    for step in steps:
        lines.append(
            f"\n#{step['n']} {step['tool']}({json.dumps(step['args'], ensure_ascii=False)})"
            f" → {'ok' if step['ok'] else 'нет'}: {step['note']}"
        )
        if step.get("text"):
            lines.append(step["text"][:2000])
        for link in step.get("links", []):
            lines.append(f"  · {link.get('url')} — {link.get('title', '')}")
    lines += ["", "Твой следующий ход — один JSON-объект:", '{"tool": "...", "args": {...}}',
              "или, если закончил:", FINAL_SHAPE]
    return "\n".join(lines)


def parse_action(text: str) -> dict:
    """Разобрать ответ модели. Мусор вокруг JSON — норма, не ошибка."""
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```[a-zA-Z]*\n?", "", raw)
        raw = re.sub(r"\n?```$", "", raw).strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", raw, re.S)
        if not match:
            return {"error": "ответ не JSON"}
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError:
            return {"error": "ответ не JSON"}
    if not isinstance(data, dict):
        return {"error": "ответ не объект"}
    if "final" in data:
        return {"final": data["final"]}
    if "tool" not in data:
        return {"error": "нет ни tool, ни final"}
    args = data.get("args")
    return {"tool": str(data["tool"]), "args": args if isinstance(args, dict) else {}}


def build_model() -> Model | None:
    """Собрать модель из окружения. None — модель не подключена.

    Переменные: AGENT_MODEL, AGENT_BASE_URL, AGENT_API_KEY.
    """
    model = os.environ.get("AGENT_MODEL", "").strip()
    if not model:
        return None
    base = os.environ.get("AGENT_BASE_URL", "https://api.deepseek.com/v1").strip()
    key = os.environ.get("AGENT_API_KEY", "").strip()
    if not key:
        log.warning("AGENT_API_KEY не задан — модель %s недоступна", model)
        return None
    return OpenAICompatModel(base, key, model)


# --------------------------------------------------------------------------
# Проверка результата
# --------------------------------------------------------------------------


def _name_tokens(full_name: str) -> list[str]:
    """Токены ФИО для поиска человека в тексте страницы.

    Порядок в русском ФИО — фамилия, имя, отчество, поэтому брать последний
    токен нельзя: это отчество. Оно встречается на странице только вместе с
    полным ФИО, и проверка «Иванов Иван Петрович» отвергала верную находку
    на странице с подписью «Иванов Иван», а страницу с одним словом
    «Петрович» принимала за доказательство.
    """
    return [token for token in re.split(r"[\s.]+", full_name or "") if len(token) >= 3]


def _name_on_page(full_name: str, ledger: Ledger) -> bool:
    """Нашлось ли ФИО в скачанных страницах.

    Требуется совпадение 2 токенов. Одного мало: фамилия «Иванов» есть в
    названии «ООО Иванов и партнеры», и это не человек. Двух достаточно,
    потому что имя и фамилия рядом в тексте почти всегда означают его.
    """
    tokens = _name_tokens(full_name)
    if not tokens:
        return ledger.contains(full_name) is not None
    matched = sum(1 for token in tokens if ledger.contains(token) is not None)
    return matched >= min(2, len(tokens))


def validate_findings(final: Any, ledger: Ledger) -> tuple[bool, str]:
    """Проверить итог агента. Возвращает (годен, причина отказа).

    Два независимых условия, и оба обязательны:
    - ссылка ведёт на страницу, которую агент скачал в этом сеансе;
    - контакт буквально встречается в тексте этой страницы.
    Второе и есть защита от красивой выдумки: модель может «вспомнить»
    правдоподобный адрес, но он не появится в скачанном документе.
    """
    if not isinstance(final, dict):
        return False, "итог не объект"
    verdict = final.get("verdict")
    if verdict not in ("yes", "unknown", "no"):
        return False, f"verdict вне допустимых: {verdict!r}"
    confidence = final.get("confidence")
    if not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
        return False, "confidence не число 0..1"
    reasoning = final.get("reasoning")
    if not isinstance(reasoning, str) or len(reasoning.strip()) < 20:
        return False, "reasoning пустой или слишком короткий"

    person = final.get("person")
    channel = final.get("channel")
    if verdict == "yes" and not person:
        return False, "yes без человека"
    if person is not None:
        if not isinstance(person, dict) or not (person.get("full_name") or "").strip():
            return False, "человек без ФИО"
        if not isinstance(channel, dict) or not (channel.get("value") or "").strip():
            return False, "человек без канала"

    if verdict == "no" and not person:
        return True, ""

    # Итог без утверждений проверять не на чем: «не нашёл» и «сайт не
    # открылся» — это отсутствие находки, а не находка. Требовать ссылку
    # здесь значило бы заставлять модель выдумать страницу, чтобы отчитаться
    # о неудаче.
    if not person and not channel:
        return True, ""

    source_url = (final.get("source_url") or "").strip()
    if not source_url:
        return False, "нет source_url"
    if not ledger.seen(source_url):
        return False, f"ссылка не открывалась в этом сеансе: {source_url}"

    if isinstance(channel, dict) and channel.get("value"):
        value = str(channel["value"]).strip()
        where = ledger.contains(value)
        if where is None:
            return False, f"канал {value!r} не встречается ни в одной скачанной странице"
        # Ссылка обязана указывать именно на ту страницу, где контакт виден.
        # Раньше здесь стояло `not ledger.seen(where)`, а `where` всегда берётся
        # из журнала — условие было мёртвым, и модель могла сослаться на одну
        # страницу, а контакт взять с другой.
        if source_url != where:
            return False, (
                f"канал {value!r} найден на {where}, а в source_url указан {source_url}"
            )

    if isinstance(person, dict) and person.get("full_name"):
        name = str(person["full_name"]).strip()
        if not _name_on_page(name, ledger):
            return False, f"человек {name!r} не встречается ни в одной скачанной странице"

    return True, ""


# --------------------------------------------------------------------------
# Цикл
# --------------------------------------------------------------------------


def ledger_dump(ledger: Ledger) -> list[dict]:
    """Журнал → JSON-совместимый вид. Нужен, чтобы сеанс можно было прервать.

    Без этого цикл живёт только внутри процесса: упал — начинай заново,
    и вместе с ним сгорел бюджет.
    """
    return [
        {
            "n": s.n,
            "tool": s.tool,
            "args": s.args,
            "ok": s.ok,
            "note": s.note,
            "url": s.url,
            "text": s.text,
            "links": s.links,
            "seconds": round(s.seconds, 2),
        }
        for s in ledger.steps
    ]


def ledger_load(steps: list[dict]) -> Ledger:
    """Журнал из JSON. Восстанавливает и текст страниц, и список доказательств."""
    ledger = Ledger()
    for item in steps or []:
        ledger.add(
            Step(
                n=int(item.get("n", 0)),
                tool=str(item.get("tool", "")),
                args=item.get("args", {}) or {},
                ok=bool(item.get("ok")),
                note=str(item.get("note", "")),
                url=str(item.get("url", "")),
                text=str(item.get("text", "")),
                links=item.get("links", []) or [],
                seconds=float(item.get("seconds", 0.0)),
            )
        )
    return ledger


def execute_step(ledger: Ledger, tools: dict[str, Tool], budget: Budget, action: dict) -> Step:
    """Выполнить один ход с охранниками. Единственная точка исполнения.

    Живёт отдельно от `Agent`, потому что ход делает не только цикл: ручной
    драйвер (`agent_driver.py`) выполняет те же ходы, когда модели нет.
    Если бы проверки жили в двух местах, они бы разошлись — и однажды агент
    пошёл бы туда, куда ручному режиму нельзя.
    """
    name = action.get("tool", "")
    args = action.get("args", {}) or {}
    n = len(ledger.steps) + 1

    def note(step: Step) -> Step:
        ledger.add(step)
        return step

    tool = tools.get(name)
    if tool is None:
        budget.spend("_step")
        return note(Step(n, "unknown", {"tool": name}, False, f"инструмента {name!r} нет в меню"))

    allowed, reason = budget.allow(name)
    if not allowed:
        budget.spend("_step")
        return note(Step(n, name, args, False, reason))

    # Адрес выбирает модель — значит проверяем его до запроса.
    target = args.get("url", "")
    if target:
        ok, why = check_url(target)
        if not ok:
            budget.spend(name)
            return note(Step(n, name, args, False, f"адрес отклонён: {why}"))
        if ledger.seen(target):
            budget.spend(name)
            return note(Step(n, name, args, False, MAX_REDIRECT_NOTE, url=target))

    started = time.monotonic()
    try:
        result = tool.run(**args)
    except TypeError as exc:
        return note(Step(n, name, args, False, f"неверные аргументы: {exc}"))
    except Exception as exc:  # noqa: BLE001 — инструмент не должен ронять прогон
        log.info("%s упал: %s", name, exc)
        return note(Step(n, name, args, False, f"инструмент упал: {type(exc).__name__}"))
    finally:
        budget.spend(name)

    return note(
        Step(
            n=n,
            tool=name,
            args=args,
            ok=bool(result.get("ok")),
            note=str(result.get("note", "")),
            url=str(result.get("url", "")),
            text=str(result.get("text", "")),
            links=result.get("links", []) or [],
            seconds=time.monotonic() - started,
        )
    )


class Agent:
    """Ограниченный цикл «реши → сделай → посмотри → реши»."""

    def __init__(
        self,
        model: Model,
        tools: dict[str, Tool] | None = None,
        budget: Budget | None = None,
        trace_dir: str | Path | None = None,
    ):
        self.model = model
        self.tools = tools or build_tools()
        self.budget = budget or Budget()
        self.trace_dir = Path(trace_dir) if trace_dir else None
        self.ledger = Ledger()

    def explore(self, company: dict) -> dict:
        """Пройти по компании. Возвращает итог, журнал и причину остановки."""
        state: dict = {"company": company, "steps": []}

        while True:
            allowed, reason = self.budget.allow("_step")
            if not allowed:
                return self._finish(state, None, reason)

            action = self.model.next_action(self._view(state))
            if "error" in action:
                return self._finish(state, None, f"модель ответила не по формату: {action['error']}")
            if "final" in action:
                return self._finish(state, action["final"], "модель закончила")

            step = self._do(action)
            state["steps"].append(step.as_view())
            if not step.ok and step.tool == "unknown":
                # Модель назвала инструмент, которого нет: это не повод падать,
                # но и не повод повторять — возвращаем ошибку в контекст.
                log.info("неизвестный инструмент: %s", step.args.get("tool"))

    def _view(self, state: dict) -> dict:
        return {
            "company": state["company"],
            "tools": [tool.as_menu() for tool in self.tools.values()],
            "steps": state["steps"],
            "budget": self.budget.view(),
        }

    def _do(self, action: dict) -> Step:
        return execute_step(self.ledger, self.tools, self.budget, action)

    def _finish(self, state: dict, final: dict | None, stop_reason: str) -> dict:
        checked, error = (True, "")
        if final is not None:
            checked, error = validate_findings(final, self.ledger)

        result = {
            "company_id": state["company"].get("id"),
            "company": state["company"].get("name", ""),
            "final": final,
            "accepted": bool(final is not None and checked),
            "reject_reason": error,
            "stop_reason": stop_reason,
            "steps": len(self.ledger.steps),
            "fetches": self.budget.fetches_used,
            "urls": sorted(self.ledger.urls()),
            "trace": self.ledger.to_json(),
        }
        if self.trace_dir is not None:
            self._write_trace(result)
        return result

    def _write_trace(self, result: dict) -> None:
        """След сеанса на диск: без него агент неотлаживаем."""
        self.trace_dir.mkdir(parents=True, exist_ok=True)
        name = f"{result['company_id'] or 'company'}.json"
        path = self.trace_dir / name
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        log.info("след агента: %s", path)
