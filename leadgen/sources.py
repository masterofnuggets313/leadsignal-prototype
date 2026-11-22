"""Источники: сайт компании, ЕГРЮЛ, генерация корпоративных email-паттернов.

Честно про границы: с сайта берём только то, что компания сама опубликовала
(команда, роли, mailto, ссылки t.me). Директор из ЕГРЮЛ без выписки недоступен —
в прототипе это фикстура, в продакшене подключается Контур.Фокус API.
"""
from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from .keywords import classify_role, has_role
from .models import Channel, Company, Evidence, Person
from .dadata import clean_person_name, extract_inn, extract_ogrn, pick_best
from .providers import build_provider
from .normalize import (
    clean_spaces,
    domain_from_url,
    email_candidate,
    find_name_candidates,
    translit,
)
from . import phones, social
from .browser import render
from .telegram import classify

log = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 LeadgenPrototype/0.1"
)

TEAM_LINK_HINTS = (
    "team", "about", "people", "company", "management", "leadership",
    "команд", "о-нас", "о нас", "онас", "о-компании", "о компании",
    "руководств", "сотрудник", "эксперт", "лица", "персонал", "компания",
    "кто-мы", "кто мы",
    # Страницы контактов и реквизитов: там лежит ИНН, без которого
    # ЕГРЮЛ не может однозначно определить юрлицо.
    "контакт", "contact", "реквизит", "requisit", "реквизиты",
)

# Страница контактов идет в обход первой: на ней телефон, а без телефона
# карточка не готова к продаже. Раньше она конкурировала за 4 слота с
# «о нас» и «команда» и часто проигрывала, оставаясь непрочитанной.
CONTACT_LINK_HINTS = ("контакт", "contact", "связаться", "rekvizit", "реквизит")

# Если номер не нашелся на обойденных страницах, идем прямо по типовым
# адресам. Пять запросов дешевле, чем лид без телефона.
PHONE_PATHS = ("/contacts", "/kontakty", "/contact", "/contacts/", "/o-kompanii/kontakty")

# Если ИНН не нашёлся по ссылкам, пробуем типовые адреса напрямую.
REQUISITES_PATHS = ("/contacts", "/requisites", "/rekvizity", "/about", "/o-kompanii")

MIN_BLOCK_LEN = 8
MAX_BLOCK_LEN = 240

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$", re.IGNORECASE)
_TG_RE = re.compile(r"t\.me/([A-Za-z0-9_]{4,32})")
# Для прохода по сырому HTML: только явные ссылки t.me, без @упоминаний,
# иначе CSS-директивы вроде @media превращаются в «каналы».
_RAW_TG_RE = re.compile(r"(?:https?://)?(?:www\.)?t\.me/([A-Za-z0-9_]{4,32})")
_TG_STOPWORDS = {"joinchat", "share", "addstickers", "addemoji", "proxy", "socks"}

# Общие адреса компании: на них отвечают, даже если это не личный ящик ЛПР.
_GENERIC_MAILBOXES = (
    "info", "sales", "hello", "mail", "office", "hr", "job", "work", "reklama",
    "pr", "press", "partner", "b2b", "client", "zakaz", "order", "support",
    "admin", "contact", "marketing", "team", "welcome", "shop",
    # «кадры» латиницей и просто «hr» в конце: cadr.t@, addonehr@
    "cadr", "kadr", "hr",
)


def is_generic_email(value: str) -> bool:
    """`sales@company.ru` — да, `a.usanov@company.ru` — нет.

    Сравниваем локальную часть целиком, ее первый кусок по разделителю или
    окончание. Проверку по началу строки убрали: она помечала общими личные
    адреса, потому что `pr` и `hr` короткие. `prokhorov@`, `promyshlennikov@`
    и `hrustalev@` начинаются с них, а `infotech@` с `info`, хотя это ящики
    живых людей. Окончание оставили: `addonehr@` это почта отдела кадров.
    """
    local = (value or "").split("@", 1)[0].lower()
    if not local:
        return False
    if local in _GENERIC_MAILBOXES or local.endswith(_GENERIC_MAILBOXES):
        return True
    head = re.split(r"[._\-+]", local, maxsplit=1)[0]
    return head in _GENERIC_MAILBOXES


def http_get(url: str, timeout: int = 12) -> requests.Response | None:
    """GET с проверкой адреса на каждом редиректе.

    Раньше здесь стоял обычный `requests.get(..., allow_redirects=True)`:
    публичный адрес мог отдать `302 → http://127.0.0.1:8000/`, и проверка
    начального URL ничего бы не дала. Разворачивание вручную стоит одного
    лишнего запроса на хоп и закрывает этот путь.
    """
    from .netguard import safe_get

    return safe_get(
        url,
        timeout=timeout,
        headers={"User-Agent": USER_AGENT, "Accept-Language": "ru,en;q=0.8"},
    )


def _decode(resp: requests.Response) -> str:
    """Русские сайты часто отдают windows-1251 без корректного заголовка."""
    if resp.encoding and resp.encoding.lower() in {"utf-8", "utf8"}:
        return resp.text
    try:
        return resp.content.decode(resp.apparent_encoding or "utf-8", errors="replace")
    except (LookupError, TypeError):
        return resp.text


class Page:
    """Страница в том виде, в каком её получил пайплайн: обычным GET или браузером."""

    __slots__ = ("text", "status_code", "rendered")

    def __init__(self, text: str, status_code: int = 200, rendered: bool = False):
        self.text = text
        self.status_code = status_code
        self.rendered = rendered

    @property
    def ok(self) -> bool:
        return self.status_code < 400 and len(self.text) > 200


def fetch(url: str, timeout: int = 12, allow_render: bool = True) -> Page | None:
    """Забрать страницу. Если GET отдал пустоту — пробуем headless-браузер.

    Пустая страница — это либо SPA без серверного рендера, либо антибот-заглушка.
    Браузер помогает в первом случае. Во втором он тоже откроет страницу, но
    получит «доступ запрещён», и это честно видно по тексту.
    """
    resp = http_get(url, timeout)
    if resp is not None and resp.status_code < 400:
        ctype = (resp.headers.get("content-type") or "").lower()
        # PDF, картинка и архив это не страница. Раньше PDF с политикой
        # конфиденциальности разбирался как HTML, и из случайных цифр в его
        # байтах извлекался телефон, которого не существует. Ложный номер
        # хуже отсутствия: по нему звонят.
        if ctype and not any(token in ctype for token in ("html", "xml", "text")):
            return None
        text = _decode(resp)
        # Порог 800, а не 400: сайты-заглушки отдают 700–800 символов меню
        # и «включите JavaScript», а настоящая страница в браузере — тысячи.
        if len(BeautifulSoup(text, "html.parser").get_text(" ", strip=True)) >= 800:
            return Page(text, resp.status_code)

    if allow_render:
        html = render(url)
        if html:
            body_len = len(BeautifulSoup(html, "html.parser").get_text(" ", strip=True))
            if resp is None or body_len > 400:
                return Page(html, 200, rendered=True)

    if resp is not None:
        return Page(_decode(resp), resp.status_code)
    return None


def find_team_links(soup: BeautifulSoup, base_url: str, limit: int = 4) -> list[str]:
    """Страницы, которые стоит обойти: сначала контакты, потом команда.

    Порядок задан не удобством, а ценой пропуска: на странице контактов лежит
    телефон и ИНН, на странице команды — люди. Без телефона лид не готов,
    поэтому контакты получают первые слоты и не вытесняются разделом «о нас».
    """
    base_host = urlparse(base_url).netloc
    contacts: list[str] = []
    others: list[str] = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("mailto:", "tel:", "#", "javascript:")):
            continue
        full = urljoin(base_url, href)
        if urlparse(full).netloc != base_host:
            continue
        probe = f"{href} {a.get_text(' ', strip=True)}".lower()
        if any(hint in probe for hint in CONTACT_LINK_HINTS):
            if full not in contacts:
                contacts.append(full)
        elif any(hint in probe for hint in TEAM_LINK_HINTS):
            if full not in others:
                others.append(full)
    return (contacts[:2] + others)[:limit]


def _text_blocks(soup: BeautifulSoup) -> list[tuple[str, object]]:
    """Короткие текстовые блоки — кандидаты в карточки людей."""
    seen: set[str] = set()
    blocks: list[tuple[str, object]] = []
    for tag in soup.find_all(["p", "li", "h2", "h3", "h4", "h5", "div", "td", "figcaption", "span"]):
        text = clean_spaces(tag.get_text(" ", strip=True))
        if not (MIN_BLOCK_LEN <= len(text) <= MAX_BLOCK_LEN):
            continue
        if text in seen:
            continue
        seen.add(text)
        blocks.append((text, tag))
    return blocks


def _emails_in(tag) -> list[str]:
    out: list[str] = []
    for a in tag.find_all("a", href=True):
        href = a["href"].strip()
        if href.lower().startswith("mailto:"):
            value = href[7:].split("?")[0].strip().lower()
            if _EMAIL_RE.match(value) and value not in out:
                out.append(value)
    return out


def _telegrams_in(tag) -> list[str]:
    out: list[str] = []
    for a in tag.find_all("a", href=True):
        match = _TG_RE.search(a["href"])
        if not match:
            continue
        username = match.group(1)
        if username.lower() in _TG_STOPWORDS or username in out:
            continue
        out.append(username)
    return out


def _social_in(tag) -> list[tuple[str, str]]:
    """Профили соцсетей в блоке: vk, github, habr, linkedin и прочие."""
    out: list[tuple[str, str]] = []
    for a in tag.find_all("a", href=True):
        network, handle = social.classify(a["href"])
        if network and (network, handle) not in out:
            out.append((network, handle))
    return out


def _phones_in(tag) -> list[str]:
    """Телефоны в блоке разметки. `tel:`-ссылки первыми: там номер машинный."""
    tel_links = [
        a["href"][4:].strip()
        for a in tag.find_all("a", href=True)
        if a["href"].lower().startswith("tel:")
    ]
    found = phones.extract_any(tag.get_text(" ", strip=True), tel_links)
    for extra in _markup_phones(tag):
        if extra not in found:
            found.append(extra)
    return found


# Номер в микроразметке: schema.org, микроформаты и data-атрибуты виджетов.
# Часть сайтов не пишет телефон в текст вообще, он есть только в `content`
# или в JSON-LD, и без этого шага компания выглядела как «телефона нет».
_PHONE_ATTRS = ("data-phone", "data-tel", "data-telephone", "data-phone-number")
_LD_TELEPHONE_RE = re.compile(r'"telephone"\s*:\s*"?([+0-9()\-\s]{7,25})"?')


def _markup_phones(scope) -> list[str]:
    """Номера из атрибутов и JSON-LD. Возвращает уже нормализованные."""
    raw: list[str] = []

    for tag in scope.find_all(attrs={"itemprop": "telephone"}):
        raw.append(tag.get("content") or tag.get_text(" ", strip=True))

    for name in _PHONE_ATTRS:
        for tag in scope.find_all(attrs={name: True}):
            raw.append(str(tag.get(name) or ""))

    for script in scope.find_all("script"):
        text = script.string or script.get_text() or ""
        if "telephone" not in text:
            continue
        raw.extend(_LD_TELEPHONE_RE.findall(text))

    out: list[str] = []
    for value in raw:
        num = phones.normalize_any(value)
        if num and num not in out:
            out.append(num)
    return out


def _is_contact_page(url: str) -> bool:
    """Страница контактов или реквизитов: номера на ней — общие по определению."""
    low = (url or "").lower()
    return any(
        marker in low
        for marker in ("contact", "kontakt", "контакт", "svyaz", "requisit", "rekvizit")
    )


def _name_tokens(full_name: str) -> list[str]:
    tokens = [translit(part) for part in full_name.split()]
    return [t for t in tokens if len(t) >= 4]


def _channel_matches_person(value: str, person: Person) -> bool:
    """Похоже ли, что канал принадлежит этому человеку, по совпадению имени."""
    probe = translit(value.split("@")[0]).lower()
    return any(tok in probe for tok in _name_tokens(person.full_name))


def extract_people(soup: BeautifulSoup, page_url: str) -> list[Person]:
    """Люди со страницы: блок, где есть роль и похожее на ФИО."""
    people: list[Person] = []
    for text, tag in _text_blocks(soup):
        role = has_role(text)
        if not role:
            continue
        names = [n for n in find_name_candidates(text) if not has_role(n)]
        if not names:
            continue
        person = Person(
            full_name=names[0],
            role=role,
            role_class=classify_role(role),
            evidence=[Evidence("website", page_url, text[:180])],
        )
        for email in _emails_in(tag):
            person.channels.append(
                Channel("email", email, "website", page_url, guessed=False)
            )
        for username in _telegrams_in(tag):
            person.channels.append(Channel("telegram", username, "website", page_url))
        for network, handle in _social_in(tag):
            person.channels.append(Channel(network, handle, "website", page_url))
        # Номер, стоящий в том же блоке, что ФИО и должность, — единственный
        # случай, когда телефон вообще можно связать с человеком. Сила 2, но
        # не «подтверждён»: см. contact_status.status().
        for phone in _phones_in(tag):
            person.channels.append(
                Channel(
                    "phone",
                    phone,
                    "website",
                    page_url,
                    strength=2,
                    check_note="номер указан в блоке сотрудника",
                )
            )
        people.append(person)

    # Второй проход: контакты со страницы, которые не попали в карточку,
    # но по имени совпадают с найденным человеком.
    page_emails: list[str] = []
    page_tgs: list[str] = []
    page_social: list[tuple[str, str]] = []
    for email in _emails_in(soup):
        if email not in page_emails:
            page_emails.append(email)
    for username in _telegrams_in(soup):
        if username not in page_tgs:
            page_tgs.append(username)
    for item in _social_in(soup):
        if item not in page_social:
            page_social.append(item)

    for person in people:
        known = {(c.kind, c.value) for c in person.channels}
        for email in page_emails:
            if ("email", email) in known:
                continue
            if _channel_matches_person(email, person):
                person.channels.append(Channel("email", email, "website", page_url, guessed=False))
        for username in page_tgs:
            if ("telegram", username) in known:
                continue
            if _channel_matches_person(username, person):
                person.channels.append(Channel("telegram", username, "website", page_url))
        for network, handle in page_social:
            if (network, handle) in known:
                continue
            if social.matches_person(network, handle, person.full_name):
                person.channels.append(Channel(network, handle, "website", page_url))

    return _dedupe_people(people)


def _dedupe_people(people: list[Person]) -> list[Person]:
    merged: dict[tuple[str, str], Person] = {}
    for person in people:
        key = (person.full_name.lower(), person.role.lower())
        if key not in merged:
            merged[key] = person
            continue
        existing = merged[key]
        for ev in person.evidence:
            if all(e.url != ev.url for e in existing.evidence):
                existing.evidence.append(ev)
        for ch in person.channels:
            if all((c.kind, c.value) != (ch.kind, ch.value) for c in existing.channels):
                existing.channels.append(ch)
    return list(merged.values())


class WebsiteSource:
    name = "website"

    def __init__(self) -> None:
        self.last_note = ""
        self.last_inn = ""
        # Каналы компании: ссылки t.me и адреса почты, которые компания
        # опубликовала сама, но которые не привязаны к конкретному человеку.
        self.company_tgs: dict[str, dict] = {}
        self.company_emails: dict[str, dict] = {}
        self.company_social: dict[tuple[str, str], dict] = {}
        # Мобильные с сайта: вход в поиск Telegram по номеру.
        self.company_phones: dict[str, dict] = {}
        # Любые номера с сайта, включая городские. Отдельно от мобильных:
        # в Telegram по городскому не пробиться, но звонить по нему можно,
        # и без него лид остается без единственного канала, который продает.
        self.all_phones: dict[str, dict] = {}
        # Общие номера (подвал, страница контактов). Хранятся отдельно, чтобы
        # потом отобрать их у сотрудников, а не выдать общий номер за личный.
        self.general_phones: dict[str, dict] = {}
        # Номера, оставшиеся у сотрудников после снятия общих.
        self.person_phones: set[str] = set()

    def _collect_company_channels(self, soup: BeautifulSoup, page_url: str,
                                  people: list[Person]) -> None:
        """Собрать контакты компании со страницы.

        Ссылка t.me в подвале или на странице контактов, адрес вида
        `sales@company.ru` и профиль `vk.com/company` — законные точки входа
        для аутрича, даже если личного контакта ЛПР не существует.
        Приглашения в приватные группы и телефонные ссылки отбрасываются
        в classify().
        """
        attributed_tg = {
            channel.value.lower()
            for person in people
            for channel in person.channels
            if channel.kind == "telegram"
        }
        attributed_mail = {
            channel.value.lower()
            for person in people
            for channel in person.channels
            if channel.kind == "email"
        }
        attributed_social = {
            (channel.kind, channel.value.lower())
            for person in people
            for channel in person.channels
            if channel.kind not in {"telegram", "email"}
        }

        for anchor in soup.find_all("a", href=True):
            href = anchor["href"].strip()
            low = href.lower()

            if low.startswith("mailto:"):
                value = low[7:].split("?")[0].strip()
                if not _EMAIL_RE.match(value):
                    continue
                if value in attributed_mail or value in self.company_emails:
                    continue
                self.company_emails[value] = {
                    "value": value,
                    "url": page_url,
                    "generic": is_generic_email(value),
                }
                continue

            kind, handle = classify(href)
            if kind in {"company", "bot"}:
                key = handle.lower()
                if key in attributed_tg or key in self.company_tgs:
                    continue
                self.company_tgs[key] = {
                    "handle": handle,
                    "url": page_url,
                    "kind": kind,
                    "context": clean_spaces(anchor.get_text(" ", strip=True))[:80],
                }
                continue

            network, social_handle = social.classify(href)
            if not network:
                continue
            key_social = (network, social_handle.lower())
            if key_social in attributed_social or key_social in self.company_social:
                continue
            self.company_social[key_social] = {
                "network": network,
                "handle": social_handle,
                "url": page_url,
            }

        # Мобильные: единственный ключ, по которому Telegram отвечает точно.
        tel_links = [
            a["href"][4:]
            for a in soup.find_all("a", href=True)
            if a["href"].lower().startswith("tel:")
        ]
        for phone in phones.extract(soup.get_text(" ", strip=True), tel_links):
            if phone not in self.company_phones:
                self.company_phones[phone] = {"phone": phone, "url": page_url}

        # Любой номер страницы. `tel:`-ссылка машинная, ей верим первой,
        # остальное добираем из текста и микроразметки.
        page_phones = phones.extract_any(soup.get_text(" ", strip=True), tel_links)
        for extra in _markup_phones(soup):
            if extra not in page_phones:
                page_phones.append(extra)
        for phone in page_phones:
            if phone not in self.all_phones:
                self.all_phones[phone] = {"phone": phone, "url": page_url}

        # Общие номера: подвал, шапка и страница контактов. Именно они не должны
        # достаться сотруднику — «номер рядом с фамилией» и «номер компании»
        # выглядят одинаково, пока не знаешь, откуда он взят.
        #
        # Шапка добавлена не для полноты: на большинстве сайтов малого бизнеса
        # телефон есть только там, а подвал пустой. Без шапки такие компании
        # попадали в базу как «телефона нет».
        general: list[str] = []
        footer = soup.find("footer")
        if footer is not None:
            general += _phones_in(footer)
        for header in soup.find_all(["header"]):
            general += _phones_in(header)
        for block in soup.find_all(attrs={"class": re.compile(r"header|topbar|top-line|shapka", re.I)}):
            general += _phones_in(block)
        if _is_contact_page(page_url):
            general += _phones_in(soup)
        for phone in general:
            if phone in self.general_phones:
                continue
            self.general_phones[phone] = {"phone": phone, "url": page_url}

        # Часть ссылок лежит не в <a>, а в скрипте, data-атрибуте или мета-теге.
        # Пример: на aquadrenag.ru VK-ссылка есть только в разметке виджета,
        # и обход по анкорам её не видел.
        raw = str(soup)

        for handle in _RAW_TG_RE.findall(raw):
            kind, value = classify("t.me/" + handle)
            if kind not in {"company", "bot"}:
                continue
            key = value.lower()
            if key in attributed_tg or key in self.company_tgs:
                continue
            self.company_tgs[key] = {
                "handle": value,
                "url": page_url,
                "kind": kind,
                "context": "из разметки страницы",
            }

        for network, social_handle in social.extract(raw):
            key_social = (network, social_handle.lower())
            if key_social in attributed_social or key_social in self.company_social:
                continue
            self.company_social[key_social] = {
                "network": network,
                "handle": social_handle,
                "url": page_url,
            }

    def _demote_general_phones(self, people: list[Person]) -> None:
        """Отобрать у сотрудников номера, которые компания публикует как общие.

        Правило простое и намеренно грубое: если номер стоит в подвале или на
        странице контактов — он общий, кем бы ни был человек в соседнем блоке.
        Обратное правило («номер рядом с ФИО значит его») даёт ложные личные
        контакты, а ложный личный контакт хуже отсутствия контакта: по нему
        звонят и попадают не туда.
        """
        if not self.general_phones:
            return
        for person in people:
            person.channels = [
                channel
                for channel in person.channels
                if not (channel.kind == "phone" and channel.value in self.general_phones)
            ]

    def crawl(self, company: Company, timeout: int = 12, max_pages: int = 4,
              delay: float = 1.0, allow_render: bool = True) -> list[Person]:
        self.last_note = ""
        self.last_inn = ""
        self.company_tgs = {}
        self.company_emails = {}
        self.company_social = {}
        self.company_phones = {}
        self.all_phones = {}
        self.general_phones = {}
        self.person_phones = set()
        site = (company.site or "").strip()
        if not site:
            self.last_note = "сайт не указан"
            return []
        if not site.startswith(("http://", "https://")):
            site = "https://" + site

        page = fetch(site, timeout, allow_render=allow_render)
        if page is None or page.status_code >= 400:
            self.last_note = "главная страница недоступна"
            log.info("%s: главная недоступна", company.name)
            return []

        soup = BeautifulSoup(page.text, "html.parser")

        # ИНН в подвале — единственный надёжный мост к ЕГРЮЛ.
        # Без него DaData ищет по названию и находит четыре разных «ООО ХОФФ».
        all_text = soup.get_text(" ", strip=True)
        self.last_inn = extract_inn(all_text) or extract_ogrn(all_text)
        if self.last_inn and not company.inn:
            company.inn = self.last_inn

        # Признак клиентского рендера: в HTML почти нет текста.
        if len(all_text) < 400:
            self.last_note = "страница почти без текста — вероятно SPA без серверного рендера"

        people = extract_people(soup, site)
        self._collect_company_channels(soup, site, people)

        for link in find_team_links(soup, site, limit=max_pages):
            time.sleep(delay)
            sub = fetch(link, timeout, allow_render=allow_render)
            if sub is None or sub.status_code >= 400:
                continue
            page_soup = BeautifulSoup(sub.text, "html.parser")
            if not self.last_inn:
                page_text = page_soup.get_text(" ", strip=True)
                found = extract_inn(page_text) or extract_ogrn(page_text)
                if found:
                    self.last_inn = found
                    if not company.inn:
                        company.inn = found
            page_people = extract_people(page_soup, link)
            self._collect_company_channels(page_soup, link, page_people)
            people.extend(page_people)

        if not people and not self.last_note:
            self.last_note = "на страницах нет карточек с ролями"

        # Последняя попытка за телефоном. Номер не нашелся на обойденных
        # страницах — идем прямо по типовым адресам контактов. Пропущенный
        # номер дороже пяти лишних запросов: без него карточка не продается.
        if not self.all_phones and not self.general_phones:
            base = site.rstrip("/")
            for path in PHONE_PATHS:
                time.sleep(delay)
                sub = fetch(base + path, timeout, allow_render=allow_render)
                if sub is None or sub.status_code >= 400:
                    continue
                self._collect_company_channels(
                    BeautifulSoup(sub.text, "html.parser"), base + path, []
                )
                if self.all_phones or self.general_phones:
                    break

        # Последняя попытка найти ИНН: типовые адреса реквизитов.
        if not self.last_inn:
            base = site.rstrip("/")
            for path in REQUISITES_PATHS:
                time.sleep(delay)
                sub = fetch(base + path, timeout, allow_render=allow_render)
                if sub is None or sub.status_code >= 400:
                    continue
                text = BeautifulSoup(sub.text, "html.parser").get_text(" ", strip=True)
                found = extract_inn(text) or extract_ogrn(text)
                if found:
                    self.last_inn = found
                    if not company.inn:
                        company.inn = found
                    break

        return self._final_people(people)

    def _final_people(self, people: list[Person]) -> list[Person]:
        """Склейка дублей и снятие общих номеров с сотрудников — в одном месте."""
        merged = _dedupe_people(people)
        self._demote_general_phones(merged)
        # Номера, оставшиеся у людей, не должны попасть в каналы компании:
        # один и тот же телефон не может быть и личным, и общим.
        self.person_phones = {
            channel.value
            for person in merged
            for channel in person.channels
            if channel.kind == "phone"
        }
        return merged


class EgrulSource:
    """Директор и учредители. Без выписки ЕГРЮЛ руководитель недоступен,
    поэтому в прототипе источник умеет и живой API, и фикстуры.

    Конкретный сервис (DaData, Контур.Фокус) подключается через
    `leadgen/providers.py`: здесь остаётся только логика «ИНН → название →
    руководитель», одинаковая для любого источника.
    """

    name = "egrul"

    def __init__(
        self,
        mode: str = "fixture",
        fixtures_dir: str | Path | None = None,
        provider=None,
    ):
        self.mode = (mode or "fixture").strip().lower()
        self.last_party = None
        self.last_note = ""
        # provider можно передать снаружи — так подключается любой новый API
        # без правки этого файла.
        self.provider = provider if provider is not None else build_provider(self.mode)
        if fixtures_dir:
            self.fixtures_dir = Path(fixtures_dir)
        else:
            self.fixtures_dir = Path(__file__).resolve().parent.parent / "data" / "fixtures" / "egrul"

    def lookup(self, company: Company) -> list[Person]:
        self.last_party = None
        self.last_note = ""
        if self.mode == "off":
            return []
        if self.provider is not None:
            if not self.provider.available():
                self.last_note = f"источник {self.provider.name} не настроен"
                return []
            try:
                return self._from_provider(company)
            except NotImplementedError as exc:
                # Источник подключён в конфиге, но не дописан. Ронять прогон
                # из-за этого нельзя: остальные компании собираются нормально,
                # а причина видна в карточке.
                self.last_note = f"источник {self.provider.name}: {exc}"
                return []
        if self.mode not in ("fixture", "off"):
            log.info("egrul: неизвестный источник %r, беру фикстуру", self.mode)
        return self._from_fixture(company)

    def _from_provider(self, company: Company) -> list[Person]:
        """Руководитель из ЕГРЮЛ через подключённый источник.

        Два пути: точный по ИНН (найден на сайте) и запасной по названию.
        Запасной помечается как неподтверждённый: по названию находятся
        четыре разных «ООО ХОФФ», и выбрать наугад значит написать не тому.
        """
        party = None
        if company.inn:
            party = self.provider.by_inn(company.inn)
            if party is None:
                self.last_note = f"ИНН {company.inn} не найден в ЕГРЮЛ"
        if party is None:
            candidates = self.provider.suggest(company.name, city=company.city)
            if not candidates:
                self.last_note = self.last_note or "юрлицо не найдено"
                return []
            party = pick_best(candidates, company.name)
            if party is None:
                self.last_note = (
                    f"по названию {len(candidates)} кандидатов — юрлицо не подтверждено"
                )
                return []
            self.last_note = "юрлицо определено по названию, не по ИНН"

        self.last_party = party

        if not party.director_name:
            self.last_note = self.last_note or "у юрлица нет данных о руководителе"
            return []

        # Управление может быть передано другой компании — тогда руководителя
        # физического лица в реестре нет, и подставлять туда название нельзя.
        director = clean_person_name(party.director_name)
        if not director:
            self.last_note = f"управляется юрлицом: {party.director_name}"
            return []

        if not party.is_active:
            self.last_note = f"юрлицо в статусе {party.status} — писать некуда"
            return []

        # Роль из ЕГРЮЛ — факт, а не догадка, поэтому role_class решающий,
        # если должность действительно руководящая.
        role = party.director_post.title() if party.director_post else "руководитель"
        role_class = "decision_maker" if party.is_director_role else classify_role(role)

        quote = f"ИНН {party.inn}, {party.director_post}"
        if not party.confirmed_by_inn:
            quote += " (юрлицо определено по названию)"

        return [
            Person(
                full_name=director,
                role=role,
                role_class=role_class,
                company=company.name,
                evidence=[Evidence("egrul", self.provider.source_url(party), quote)],
            )
        ]

    def _from_fixture(self, company: Company) -> list[Person]:
        key = company.inn.strip() if company.inn else re.sub(r"\W+", "-", company.name.lower())
        path = self.fixtures_dir / f"{key}.json"
        if not path.exists():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("egrul fixture %s: %s", path, exc)
            return []

        source_url = data.get("source_url", "https://egrul.nalog.ru")
        people: list[Person] = []
        for record in data.get("people", []):
            role = record.get("role", "")
            people.append(
                Person(
                    full_name=record["full_name"],
                    role=role,
                    role_class=classify_role(role),
                    company=company.name,
                    evidence=[
                        Evidence("egrul", source_url, record.get("note", "выписка ЕГРЮЛ"))
                    ],
                )
            )
        return people


def email_candidates(
    person: Person, domain: str, pattern: dict | None = None
) -> list[Channel]:
    """Один лучший адрес вместо шести догадок.

    Шесть вариантов на человека — это не выбор, а спам: клиент не знает,
    какой из них настоящий, и отправляет письмо в шесть ящиков сразу. Поэтому
    адрес один, а неопределенность показывается уверенностью и примечанием,
    а не количеством строк в выгрузке.

    Шаблон приходит снаружи: он выучен по адресам, которые компания уже
    опубликовала (`infer_email_pattern`). Если шаблон не выведен, берется
    самый частый вариант с низкой уверенностью, и это написано в карточке.
    """
    if not domain:
        return []
    address = email_candidate(person.full_name, domain, pattern)
    if not address:
        return []

    info = pattern or {}
    if info.get("known"):
        note = (
            f"шаблон домена {info.get('template')}, подтвержден "
            f"{info.get('votes', 0)} адресами из {info.get('checked', 0)}; "
            f"уверенность {float(info.get('confidence', 0)):.2f}"
        )
    else:
        note = (
            "шаблон домена не выведен, взят самый частый вариант; "
            f"уверенность {float(info.get('confidence', 0.25)):.2f}"
        )

    return [
        Channel(
            "email",
            address,
            "email_pattern",
            f"pattern:{domain}",
            is_valid=False,
            check_note=note,
            guessed=True,
        )
    ]


def domain_for(company: Company) -> str:
    return domain_from_url(company.site)
