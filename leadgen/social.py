"""Соцсети как каналы: извлечение профилей со страниц и проверка существования.

Принцип тот же, что с Telegram: профиль берётся оттуда, где человек или
компания опубликовали его сами. Ссылка на `vk.com` в подвале сайта — факт,
а не догадка. Профиль, придуманный из ФИО, — догадка, и мы её не выдаём.

Что проверяется точно (замерено, не предположено):

| Сеть | Проверка | Результат |
|---|---|---|
| GitHub | `api.github.com/users/<login>` | 200/404 + имя, компания, био |
| VK | `vk.com/<id>` | 200 у реального, 404 у выдуманного |
| Habr | `habr.com/ru/users/<login>/` | 200 у реального, 404 у выдуманного |
| LinkedIn | — | блокирует и запросы, и проверку |
| TenChat, X, OK, Дзен | — | отдаём ссылку без проверки |

GitHub ценен отдельно: в поле `company` человек часто сам пишет работодателя,
а в `bio` — должность. Это независимое подтверждение личности, а не догадка.
"""
from __future__ import annotations

import logging
import os
import re

import requests

from .normalize import translit

log = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 LeadgenPrototype/0.1"
)

# Порядок важен для выбора «лучшего» канала: сначала то, что реально читают.
NETWORK_ORDER = ["telegram", "email", "github", "vk", "habr", "tenchat", "linkedin", "x", "ok", "dzen", "max", "whatsapp"]

# Пути, которые встречаются у всех сетей и профилями не являются.
# `vk.com/js` нашёлся в разметке Stockmann как обычная ссылка на скрипт.
_COMMON_SERVICE = {
    "js", "css", "img", "images", "image", "static", "assets", "files", "fonts",
    "api", "cdn", "media", "upload", "uploads", "swf", "favicon", "robots",
}

# Служебные пути: это не профили.
_SERVICE = {
    "vk": {"wall", "video", "photo", "audio", "doc", "share", "away", "im", "feed",
           "search", "groups", "topic", "board", "app", "write", "settings",
           "friends", "login", "help", "support", "dev", "apps", "music",
           # VK отдаёт 200 на служебные пути, и проверка принимает их за профиль.
           # `vk.com/rtrg` — ретаргетинг-редирект, а не человек.
           "rtrg", "cc", "act", "poll", "note", "market", "stories", "clips",
           "mini", "artist", "away.php", "vk"},
    "github": {"orgs", "topics", "features", "about", "pricing", "login", "join",
               "search", "explore", "settings", "apps", "marketplace", "sponsors",
               "collections", "trending", "new", "site", "security", "enterprise"},
    "x": {"intent", "share", "home", "search", "i", "hashtag", "explore", "settings"},
    "tenchat": {"post", "posts", "search", "login", "registration", "company"},
    "ok": {"video", "photo", "group", "messages", "search", "help"},
    "dzen": {"profile", "media", "video", "search", "help"},
}

# Логин заканчивается там, где начинается символ, не входящий в логин.
# Перед доменом обязательна граница: без неё `yandex.com/maps` совпадает
# с шаблоном `x.com`, а `blok.ru` — с `ok.ru`. Проверено на живой выборке.
_URL_RULES = [
    ("github", re.compile(r"(?<![A-Za-z0-9-])(?:https?://)?(?:www\.)?github\.com/([A-Za-z0-9][A-Za-z0-9-]{0,38})(?![A-Za-z0-9-])", re.I)),
    ("habr", re.compile(r"(?<![A-Za-z0-9-])(?:https?://)?(?:www\.)?habr\.com/(?:ru/)?users/([A-Za-z0-9_-]{2,40})(?![A-Za-z0-9_-])", re.I)),
    ("vk", re.compile(r"(?<![A-Za-z0-9-])(?:https?://)?(?:www\.|m\.)?vk\.com/([A-Za-z0-9_.]{2,64})(?![A-Za-z0-9_.-])", re.I)),
    ("linkedin", re.compile(r"(?<![A-Za-z0-9-])(?:https?://)?(?:www\.|[a-z]{2}\.)?linkedin\.com/in/([A-Za-z0-9_-]{3,80})(?![A-Za-z0-9_-])", re.I)),
    ("tenchat", re.compile(r"(?<![A-Za-z0-9-])(?:https?://)?(?:www\.)?tenchat\.ru/([A-Za-z0-9_-]{2,60})(?![A-Za-z0-9_-])", re.I)),
    ("x", re.compile(r"(?<![A-Za-z0-9-])(?:https?://)?(?:www\.)?(?:x|twitter)\.com/([A-Za-z0-9_]{2,15})(?![A-Za-z0-9_])", re.I)),
    ("ok", re.compile(r"(?<![A-Za-z0-9-])(?:https?://)?(?:www\.)?ok\.ru/([A-Za-z0-9_.-]{2,60})(?![A-Za-z0-9_.-])", re.I)),
    ("dzen", re.compile(r"(?<![A-Za-z0-9-])(?:https?://)?(?:www\.)?dzen\.ru/(?:id/)?([A-Za-z0-9_.-]{2,60})(?![A-Za-z0-9_.-])", re.I)),
    # MAX — мессенджер, куда уходят из Telegram. Ссылки вида max.ru/<логин>
    # или max.ru/u/<id>; проверять существование публично нечем, поэтому
    # берём как есть, без отметки «подтверждён».
    ("max", re.compile(r"(?<![A-Za-z0-9-])(?:https?://)?(?:www\.)?max\.ru/(?:u/)?([A-Za-z0-9_.-]{2,64})(?![A-Za-z0-9_.-])", re.I)),
    # WhatsApp: wa.me/<номер> или api.whatsapp.com/send?phone=<номер>.
    ("whatsapp", re.compile(r"(?<![A-Za-z0-9-])(?:https?://)?(?:www\.)?wa\.me/(\d{10,15})", re.I)),
]

# Что умеем проверять точно.
_EXACT_CHECK = {"github", "vk", "habr"}
# Что не проверяем и не делаем вид, что проверили.
_NO_CHECK_REASON = {
    "linkedin": "LinkedIn блокирует автоматические запросы",
    "tenchat": "TenChat не даёт различить профиль и заглушку",
    "x": "X требует авторизации",
    "ok": "OK.ru не различает профиль и заглушку",
    "dzen": "Дзен не различает профиль и заглушку",
    "max": "MAX не даёт проверить существование профиля",
    "whatsapp": "WhatsApp не подтверждает, что номер зарегистрирован",
}


def _handle_ok(network: str, handle: str) -> bool:
    """Годится ли найденный логин в профили.

    Одна проверка на `classify` и `extract`: раньше правила были продублированы,
    и любой новый служебный путь приходилось добавлять в двух местах.
    """
    if not handle:
        return False
    head = re.split(r"[.]", handle)[0].lower()
    if head in _COMMON_SERVICE or head in _SERVICE.get(network, set()):
        return False
    if re.search(r"\.(php|html?|aspx?)$", handle, re.I):
        return False
    return not _is_object_id(handle)


def classify(raw: str) -> tuple[str, str]:
    """Разобрать ссылку. Возвращает (сеть, логин) или ("", "")."""
    text = (raw or "").strip()
    if not text:
        return "", ""

    for network, pattern in _URL_RULES:
        match = pattern.search(text)
        if not match:
            continue
        handle = match.group(1).strip("/.")
        if not _handle_ok(network, handle):
            continue
        # vk.com/id123 — валидный профиль, club123 — сообщество.
        return network, handle

    return "", ""


def _is_object_id(handle: str) -> bool:
    """Идентификатор виджета, а не профиль.

    На stockmann.ru в разметке Дзена лежит `dzen.ru/61152d1b4688510c213054df` —
    это id виджета в базе, а не человек и не канал.
    """
    return bool(re.fullmatch(r"[0-9a-f]{16,}", handle or "", re.I))


def extract(text_or_urls) -> list[tuple[str, str]]:
    """Достать все профили из строки или списка ссылок, без дублей.

    По тексту ищем все вхождения: в разметке одна страница часто содержит
    несколько ссылок (VK в JSON-LD, Дзен в футере, GitHub в подписи).
    """
    items = [text_or_urls] if isinstance(text_or_urls, str) else list(text_or_urls)
    out: list[tuple[str, str]] = []
    for item in items:
        found = False
        for network, pattern in _URL_RULES:
            for match in pattern.finditer(item):
                found = True
                handle = match.group(1).strip("/.")
                if not _handle_ok(network, handle):
                    continue
                if (network, handle) not in out:
                    out.append((network, handle))
        if not found:
            network, handle = classify(item)
            if network and (network, handle) not in out:
                out.append((network, handle))
    return out


# Домены не выводятся из названия сети: `ok.ru`, `tenchat.ru`, `dzen.ru`
# — не `.com`. Ошибка в этом месте даёт ссылку, которая ведёт в никуда.
_DOMAINS = {
    "telegram": "t.me",
    "vk": "vk.com",
    "ok": "ok.ru",
    "tenchat": "tenchat.ru",
    "dzen": "dzen.ru",
    "x": "x.com",
    "github": "github.com",
    "habr": "habr.com",
}


def profile_url(network: str, handle: str) -> str:
    if network == "habr":
        return f"https://habr.com/ru/users/{handle}/"
    if network == "linkedin":
        return f"https://www.linkedin.com/in/{handle}"
    domain = _DOMAINS.get(network, f"{network}.com")
    return f"https://{domain}/{handle}"


def _github_token() -> str:
    return os.environ.get("GITHUB_TOKEN", "").strip()


def _check_github(handle: str, timeout: int) -> tuple[int, str, str]:
    headers = {"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"}
    token = _github_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        resp = requests.get(
            f"https://api.github.com/users/{handle}", headers=headers, timeout=timeout
        )
    except requests.RequestException as exc:
        return 0, f"не проверено: сеть недоступна ({type(exc).__name__})", ""

    if resp.status_code == 404:
        return 0, "профиль не существует (GitHub API)", ""
    if resp.status_code == 403:
        return 0, "не проверено: лимит GitHub API", ""
    if resp.status_code != 200:
        return 0, f"не проверено: GitHub ответил {resp.status_code}", ""

    try:
        data = resp.json()
    except ValueError:
        return 0, "не проверено: GitHub вернул не JSON", ""

    name = (data.get("name") or "").strip()
    company = (data.get("company") or "").strip().lstrip("@")
    bio = (data.get("bio") or "").strip()
    parts = [name or data.get("login", handle)]
    if company:
        parts.append(f"компания: {company}")
    if bio:
        parts.append(bio[:80])
    return 2, "профиль существует (GitHub API)", " · ".join(parts)


def _check_html(network: str, handle: str, timeout: int) -> tuple[int, str, str]:
    """VK и Habr различают существующий профиль и заглушку кодом ответа."""
    url = profile_url(network, handle)
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": USER_AGENT, "Accept-Language": "ru,en;q=0.8"},
            timeout=timeout,
            allow_redirects=True,
        )
    except requests.RequestException as exc:
        return 0, f"не проверено: сеть недоступна ({type(exc).__name__})", ""

    if resp.status_code == 404:
        return 0, f"профиль не существует ({network})", ""
    if resp.status_code != 200:
        return 0, f"не проверено: {network} ответил {resp.status_code}", ""

    title = re.search(r"<title>(.*?)</title>", resp.text, re.S)
    name = re.sub(r"\s+", " ", title.group(1)).strip() if title else ""
    # «Иван Иванов | ВКонтакте», «admin aka admin - / Хабр» → только имя.
    name = re.split(r"\s*[|—–]\s*|\s+aka\s+|\s+-\s+", name)[0].strip()[:80]
    return 2, f"профиль существует ({network})", name


def check(network: str, handle: str, timeout: int = 10) -> tuple[int, str, str]:
    """Проверить профиль. Возвращает (сила, пояснение, подпись профиля).

    2 — существование подтверждено, 1 — не проверено, но опубликован,
    0 — не подтверждено (это не значит «не существует»).
    """
    if not network or not handle:
        return 0, "некорректный профиль", ""
    if network == "github":
        return _check_github(handle, timeout)
    if network in _EXACT_CHECK:
        return _check_html(network, handle, timeout)
    return 0, _NO_CHECK_REASON.get(network, "проверка не поддерживается"), ""


def matches_person(network: str, handle: str, full_name: str) -> bool:
    """Похож ли логин на имя человека: `ivan.petrov`, `ipetrov`, `petrov-ivan`.

    Один короткий хит не считаем: логин `ivanov` не должен приклеиться
    к человеку «Иван Петров» только из-за имени.
    """
    probe = re.sub(r"[^a-z0-9]", "", (handle or "").lower())
    if not probe:
        return False
    tokens = [translit(part).lower() for part in (full_name or "").split() if len(part) >= 3]
    hits = [t for t in tokens if len(t) >= 4 and t in probe]
    if len(hits) >= 2:
        return True
    return len(hits) == 1 and len(hits[0]) >= 6


def matches_company(network: str, handle: str, company_name: str, domain: str) -> bool:
    """Похож ли профиль на сообщество компании."""
    probe = re.sub(r"[^a-z0-9]", "", (handle or "").lower())
    if not probe:
        return False

    stem = re.sub(r"[^a-z0-9]", "", (domain or "").split(".")[0].lower())
    if len(stem) >= 4 and stem in probe:
        return True
    # Короткий домен не сравниваем целиком, но первые буквы обычно совпадают:
    # «Синергия» → synergyteam, канал → synergyunivers.
    if len(stem) >= 6 and stem[:6] in probe:
        return True

    latin = re.sub(r"[^a-z0-9]", "", translit(company_name or "").lower())
    if len(latin) >= 5 and latin in probe:
        return True
    return len(latin) >= 6 and latin[:6] in probe


def attribution_note(network: str, handle: str, company_name: str, domain: str) -> str:
    """Пометка о сомнении в принадлежности профиля компании.

    Ссылка на чужой профиль на своём сайте — обычное дело: партнёры, клиенты,
    разработчик. Молча выдать её за контакт компании нельзя, но и выбросить
    жалко: это факт со страницы. Поэтому показываем с пометкой.
    """
    if matches_company(network, handle, company_name, domain):
        return ""
    return "не совпадает с названием компании — возможно, партнёр или бренд"


# --- Подтверждение профиля по содержимому -----------------------------------
#
# Логин почти ничего не говорит: `ushalmusic` — это «Ушаков Александр
# Александрович», музыкант из Лесозаводска, а не директор НОРДТЕКСа. Единственный
# способ отличить своего от однофамильца — прочитать сам профиль и потребовать,
# чтобы в нём были И имя человека, И название компании. Это дороже, зато
# превращает догадку в факт, а факт можно показать с цитатой.

# Эти сети рисуются в браузере: обычный GET отдаёт заглушку в 51 символ.
_RENDERED = {"vk", "ok", "tenchat", "dzen", "x", "linkedin"}

_TEXT_CACHE: dict[tuple[str, str], tuple[int, str]] = {}

# Мусор, который не относится к человеку, но встречается в каждом профиле.
_GROUP_MARKERS = ("сообщество", "публичная страница", "паблик", "группа компаний")
_PERSON_MARKERS = ("родился", "родилась", "друзей", "друзья", "живет в", "день рождения")

# Организационно-правовые формы: по ним компанию не опознать.
_LEGAL = {
    "ооо", "оао", "зао", "пао", "ао", "ип", "нко", "llc", "ltd", "inc", "gmbh",
    "корпорация", "группа", "групп", "компания", "холдинг", "предприятие",
    "центр", "школа", "фирма", "торговый", "дом",
}


def _html_to_text(raw: str) -> str:
    """Видимый текст: без скриптов, стилей и тегов."""
    if not raw:
        return ""
    body = re.sub(r"<script.*?</script>|<style.*?</style>", " ", raw, flags=re.S | re.I)
    body = re.sub(r"<[^>]+>", " ", body)
    body = (
        body.replace("&nbsp;", " ").replace("&amp;", "&").replace("&quot;", '"')
        .replace("&#39;", "'").replace("&lt;", "<").replace("&gt;", ">")
    )
    return re.sub(r"\s+", " ", body).strip()


def profile_text(network: str, handle: str, timeout: int = 15) -> tuple[int, str]:
    """Прочитать профиль. Возвращает (код ответа, видимый текст).

    Сначала пробуем обычный GET — он дешевле. Если текста нет (сеть отдаёт
    пустую заглушку), идём браузером: VK и TenChat без JS не отдают ничего.
    """
    key = (network, (handle or "").lower())
    if key in _TEXT_CACHE:
        return _TEXT_CACHE[key]

    url = profile_url(network, handle)
    status, text = 0, ""

    if network not in _RENDERED:
        try:
            resp = requests.get(
                url,
                headers={"User-Agent": USER_AGENT, "Accept-Language": "ru,en;q=0.8"},
                timeout=timeout,
                allow_redirects=True,
            )
            status, text = resp.status_code, _html_to_text(resp.text)
        except requests.RequestException:
            status, text = 0, ""

    if len(text) < 200 and network in _RENDERED:
        try:
            from .browser import render

            # Вторая попытка с большим ожиданием: VK под нагрузкой отдаёт
            # каркас страницы раньше, чем подставит содержимое профиля.
            for wait in (8000, 14000):
                html = render(url, timeout_ms=timeout * 1000, wait_ms=wait)
                if not html:
                    continue
                rendered = _html_to_text(html)
                if len(rendered) > len(text):
                    status, text = 200, rendered
                if len(text) >= 200:
                    break
        except Exception as exc:  # noqa: BLE001 — браузер может не подняться
            log.info("профиль %s/%s не отрисован: %s", network, handle, exc)

    _TEXT_CACHE[key] = (status, text)
    return status, text


def _norm(text: str) -> str:
    return re.sub(r"[^а-яa-z0-9]+", " ", (text or "").lower().replace("ё", "е")).strip()


def _token_in(probe: str, token: str) -> bool:
    """Токен есть в тексте кириллицей или латиницей (транслит)."""
    if not token:
        return False
    if _norm(token) and _norm(token) in probe:
        return True
    latin = re.sub(r"[^a-z0-9]", "", translit(token).lower())
    return bool(latin) and len(latin) >= 4 and latin in probe.replace(" ", "")


def _is_patronymic(token: str) -> bool:
    return bool(re.search(r"(ович|евич|ьевич|овна|евна|ична|инична)$", token.lower()))


def mentions_person(text: str, full_name: str) -> bool:
    """Назван ли в тексте именно этот человек.

    Отчество прощаем: на страницах «О себе» его часто нет. Фамилию и имя — нет.
    """
    probe = _norm(text)
    if not probe:
        return False
    tokens = [t for t in re.split(r"\s+", full_name or "") if len(t) >= 3]
    if not tokens:
        return False
    missing = [t for t in tokens if not _token_in(probe, t)]
    if not missing:
        return True
    return len(missing) == 1 and _is_patronymic(missing[0]) and len(tokens) >= 3


def _company_probes(company_name: str, domain: str) -> list[str]:
    out: list[str] = []
    stem = re.sub(r"[^a-z0-9]", "", (domain or "").split(".")[0].lower())
    if len(stem) >= 4:
        out.append(stem)
    for word in re.split(r"[\s,«»\"'()\-]+", company_name or ""):
        word = word.strip().lower().replace("ё", "е")
        if len(word) >= 5 and word not in _LEGAL:
            out.append(word)
    latin = re.sub(r"[^a-z0-9]", "", translit(company_name or "").lower())
    if len(latin) >= 6:
        out.append(latin)
    return out


def mentions_company(text: str, company_name: str, domain: str) -> bool:
    """Упомянута ли компания — по домену, названию или его началу.

    Сравниваем и первые 6 букв: в профиле пишут «Ахмадуллин», а в реестре
    «Ахмадуллина» — словоформы расходятся, основа остаётся.
    """
    probe = _norm(text)
    if not probe:
        return False
    flat = probe.replace(" ", "")
    for needle in _company_probes(company_name, domain):
        if needle in flat:
            return True
        if len(needle) >= 6 and needle[:6] in flat:
            return True
    return False


def profile_kind(text: str) -> str:
    """`group`, `person` или `unknown`.

    Порядок проверки важен: у личной страницы VK тоже есть «подписчики»,
    поэтому сообществом считаем только по прямым словам «сообщество»,
    «публичная страница», «паблик».
    """
    probe = _norm(text)
    if not probe:
        return "unknown"
    if any(marker in probe for marker in _GROUP_MARKERS):
        return "group"
    if any(marker in probe for marker in _PERSON_MARKERS):
        return "person"
    return "unknown"


# Признаки того, что страница действительно отрисовалась, а не отдала каркас.
# VK под нагрузкой присылает оболочку с кнопками «Войти» — текста в ней много,
# компании в ней нет, и без этой проверки живой канал выглядел бы «шумом».
_READ_MARKERS = {
    "vk": ("подписчик", "участник", "друз", "сообществ"),
    "ok": ("подписчик", "участник", "друз", "групп"),
    "habr": ("рейтинг", "публикац", "карма", "активност", "подписчик"),
    "github": ("repositor", "followers", "contributions", "repos"),
    "dzen": ("подписчик", "публикац", "канал"),
    "tenchat": ("подписчик", "публикац", "профил"),
}


def read_is_reliable(network: str, text: str) -> bool:
    """Похоже ли, что страница профиля действительно прочитана.

    Нужна, чтобы отличать «в профиле нет компании» от «профиль не открылся».
    Второе — не повод выбрасывать ссылку, которую опубликовала сама компания.
    """
    if len(text or "") < 300:
        return False
    markers = _READ_MARKERS.get(network)
    if not markers:
        return True
    probe = _norm(text)
    return any(marker in probe for marker in markers)


def quote_around(text: str, needles: list[str], width: int = 120) -> str:
    low = text.lower()
    for needle in needles:
        if not needle:
            continue
        pos = low.find(needle.lower())
        if pos < 0:
            continue
        start = max(0, pos - width // 2)
        return text[start:start + width].strip()
    return text[:width].strip()


def confirm_profile(
    network: str, handle: str, full_name: str, company_name: str, domain: str
) -> dict:
    """Прочитать профиль и сказать, чей он.

    Возвращает словарь с флагами:
      person_match  — в профиле назван этот человек;
      company_match — в профиле упомянута компания;
      confirmed     — это личный профиль человека из этой компании;
      kind          — `person` / `group` / `unknown`.

    `confirmed` требует обоих совпадений и того, что страница — человек.
    Страница сообщества не может быть личным каналом, даже если имя совпало.
    """
    status, text = profile_text(network, handle)
    readable = read_is_reliable(network, text)
    kind = profile_kind(text) if readable else "unknown"
    person_hit = mentions_person(text, full_name) if (readable and full_name) else False
    company_hit = mentions_company(text, company_name, domain) if readable else False

    quote = ""
    if readable:
        needles = [t for t in re.split(r"\s+", full_name or "") if len(t) >= 4]
        quote = quote_around(text, needles)

    if status == 0 or not text:
        note = "профиль не прочитан: сеть недоступна"
    elif not readable:
        note = "профиль не прочитан: страница отдала каркас вместо содержимого"
    elif kind == "group":
        note = "страница сообщества, а не человека"
    elif person_hit and company_hit:
        note = "профиль называет человека и компанию"
    elif person_hit:
        note = "назван человек, компания не упомянута"
    elif company_hit:
        note = "упомянута компания, человек не назван"
    else:
        note = "ни человек, ни компания в профиле не упомянуты"

    return {
        "network": network,
        "handle": handle,
        "url": profile_url(network, handle),
        "status": status,
        "kind": kind,
        "reliable": readable,
        "person_match": person_hit,
        "company_match": company_hit,
        "confirmed": bool(readable and kind == "person" and person_hit and company_hit),
        "quote": quote,
        "note": note,
    }
