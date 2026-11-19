"""Telegram как канал связи: извлечение ссылок и проверка существования.

Честно про границы, чтобы не продавать несуществующую функцию:

1. Личные @username нельзя «найти поиском по Telegram». Публичные каталоги
   (lyzem.com, tlgrm.ru, tgstat.ru) индексируют НАЗВАНИЯ каналов, а не людей.
   Проверено: запрос «Аркадий Усачев» отдаёт случайные каналы «Аркадий»,
   запрос по названию компании часто отдаёт ноль. Поэтому «поиска ЛПР в
   Telegram» в этом модуле нет и быть не может.

2. Откуда хендл берётся на самом деле — со страницы, где человек опубликован
   сам: команда на сайте, пресс-центр, конференция, профиль основателя.
   Хендл без такой страницы — это догадка, и мы её не выдаём за находку.

3. Точная проверка существования — только GET https://t.me/<username>.
   Из этой среды t.me недоступен (proxy/ConnectTimeout), поэтому есть
   запасная ПОЛОЖИТЕЛЬНАЯ проверка через каталог tlgrm.ru:
   200 = канал точно существует (+ название для атрибуции),
   404 = «нет в каталоге», а НЕ «не существует» (реальный @otdel_prodazh там 404).

4. Ссылки-приглашения (t.me/+hash, joinchat) и телефонные ссылки (t.me/79...)
   отбрасываются: первые не проверяются, вторые содержат персональные данные.
"""
from __future__ import annotations

import logging
import re

import requests

from .normalize import translit

log = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 LeadgenPrototype/0.1"
)

# Telegram: 5-32 символа, начинается с буквы, дальше буквы/цифры/подчёркивание.
_HANDLE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{4,31}$")
_TG_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/([^\s\"'<>?#]+)",
    re.IGNORECASE,
)
_AT_RE = re.compile(r"(?<![A-Za-z0-9_@])@([A-Za-z][A-Za-z0-9_]{4,31})(?![A-Za-z0-9_])")
_PHONE_RE = re.compile(r"\+?\d[\d_-]{6,}")

# Служебные пути t.me — это не каналы.
_RESERVED = {
    "joinchat", "share", "addstickers", "addemoji", "proxy", "socks", "iv",
    "s", "c", "k", "setlanguage", "login", "confirmphone", "bg", "invoice",
}

# Виды ссылок. Наружу отдаём только company/person — остальное бесполезно для аутрича.
LinkKind = str  # "company" | "bot" | "invite" | "phone" | "reserved"


def classify(raw: str) -> tuple[LinkKind, str]:
    """Разобрать ссылку или @упоминание. Возвращает (вид, значение).

    Значение для company/bot — чистый username без @. Для остальных — пусто.
    """
    text = (raw or "").strip()
    if not text:
        return "reserved", ""

    handle = ""
    url_match = _TG_URL_RE.search(text)
    if url_match:
        handle = url_match.group(1).strip("/")
    else:
        at_match = _AT_RE.search(text)
        if at_match:
            handle = at_match.group(1)
        else:
            # Голый хендл без ссылки и без @ — тоже принимаем,
            # иначе extract() не умеет разбирать списки.
            bare = text.lstrip("@")
            if _HANDLE_RE.match(bare) or _PHONE_RE.fullmatch(bare):
                handle = bare
            else:
                return "reserved", ""

    low = handle.lower()

    # Приглашение в приватную группу: t.me/+hash или t.me/joinchat/hash.
    if handle.startswith("+") or low == "joinchat":
        return "invite", ""

    if low in _RESERVED:
        return "reserved", ""

    # Телефонная ссылка вида t.me/79639968124 — это персональные данные,
    # мы их не собираем и не храним.
    if handle[0].isdigit() or _PHONE_RE.fullmatch(handle):
        return "phone", ""

    if not _HANDLE_RE.match(handle):
        return "reserved", ""

    if low.endswith("bot"):
        return "bot", handle

    return "company", handle


def extract(text_or_urls) -> list[str]:
    """Достать все осмысленные хендлы из строки или списка ссылок."""
    items = [text_or_urls] if isinstance(text_or_urls, str) else list(text_or_urls)
    out: list[str] = []
    for item in items:
        found = _TG_URL_RE.findall(item) + _AT_RE.findall(item)
        if not found:
            found = [item]
        for candidate in found:
            kind, handle = classify(candidate)
            if kind in {"company", "bot"} and handle not in out:
                out.append(handle)
    return out


def _tme_title(html: str) -> str:
    match = re.search(r'property="og:title" content="([^"]*)"', html)
    return match.group(1).strip() if match else ""


# t.me в закрытых сетях висит до таймаута — по 10 секунд на каждый хендл.
# После первого провала пропускаем его на несколько вызовов, но не навсегда:
# сеть может вернуться, и тогда точная проверка снова заработает.
_TME_SKIP = {"remaining": 0}
_TME_SKIP_CALLS = 50


def _catalog_title(html: str) -> str:
    """«Pavel Durov (@Durov) • Посты и статистика канала» → «Pavel Durov»."""
    raw = _tme_title(html)
    if not raw:
        match = re.search(r"<title>(.*?)</title>", html, re.S)
        raw = match.group(1).strip() if match else ""
    return re.split(r"\s*[•|]\s*", raw)[0].strip()


def check_handle(username: str, timeout: int = 10) -> tuple[int, str, str]:
    """Проверить хендл. Возвращает (сила, пояснение, название канала).

    Сила: 2 — подтверждён по t.me, 1 — есть в каталоге tlgrm.ru,
          0 — не подтверждён (это не значит «не существует»).
    """
    kind, handle = classify("@" + (username or "").lstrip("@"))
    if kind not in {"company", "bot"}:
        return 0, "некорректный username", ""

    # 1. Точная проверка. Если сеть до t.me есть — это единственный
    #    источник, который умеет отвечать «нет».
    if _TME_SKIP["remaining"] > 0:
        _TME_SKIP["remaining"] -= 1
    else:
        try:
            resp = requests.get(
                f"https://t.me/{handle}",
                timeout=min(timeout, 6),
                headers={"User-Agent": USER_AGENT},
                allow_redirects=True,
            )
            if resp.status_code == 200 and (
                "tgme_page_title" in resp.text or "tgme_page_extra" in resp.text
            ):
                return 2, "профиль существует (t.me)", _tme_title(resp.text)
            if resp.status_code == 404:
                return 0, "профиль не существует (t.me)", ""
        except requests.RequestException:
            # Не «нет», а «не проверили»: падаем в каталог.
            _TME_SKIP["remaining"] = _TME_SKIP_CALLS

    # 2. Запасная положительная проверка через каталог.
    try:
        resp = requests.get(
            f"https://tlgrm.ru/channels/@{handle}",
            timeout=timeout,
            headers={"User-Agent": USER_AGENT},
            allow_redirects=True,
        )
        if resp.status_code == 200:
            title = _catalog_title(resp.text)
            return 1, "есть в каталоге tlgrm.ru (t.me недоступен)", title
        return 0, "не проверено: t.me недоступен, в каталоге нет", ""
    except requests.RequestException as exc:
        return 0, f"не проверено: сеть недоступна ({type(exc).__name__})", ""


def looks_like_company(username: str, company_name: str, domain: str) -> bool:
    """Похож ли хендл на канал этой компании.

    Нужно только для ссылок из ВНЕШНИХ каталогов. Если ссылка лежит на сайте
    самой компании, атрибуция уже доказана самой страницей и эта проверка
    не применяется (иначе теряются реальные каналы вроде @synergyunivers
    у «Синергии»).

    Правило узкое намеренно: только домен или название. Иначе «Лидер Продаж»
    подтянет случайный канал про продажи.
    """
    probe = (username or "").lower().replace("_", "")
    if not probe:
        return False

    stem = (domain or "").split(".")[0].lower().replace("-", "")
    if len(stem) >= 4 and stem in probe:
        return True

    # Название без пробелов и знаков: «Земля МО» → «землямо».
    name_key = re.sub(r"[^a-zа-я0-9]", "", (company_name or "").lower())
    if len(name_key) >= 5 and name_key in probe:
        return True

    # То же название латиницей: «Земля МО» → «zemlyamo».
    latin = re.sub(r"[^a-z0-9]", "", translit(company_name or "").lower())
    return len(latin) >= 5 and latin in probe
