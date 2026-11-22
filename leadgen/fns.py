"""Прозрачный бизнес ФНС: пул компаний по субъекту и ОКВЭД.

Зачем второй источник к реестру МСП. `rmsp.nalog.ru` отдает только первые 10
записей по строке запроса и не умеет фильтровать по региону: на запрос «клининг»
по Свердловской области приходили компании из Майкопа. Прозрачный бизнес это тот
же реестр ФНС, но с фильтрами по субъекту и по ОКВЭД и с рабочей пагинацией.
Проверено 22.11.2026: ОКВЭД 81.21 по Свердловской области дает 183 компании,
страницы отдаются по 50, номера страниц не повторяются.

Как устроен протокол. Сервис отвечает не сразу: первый POST с формой поиска
возвращает идентификатор задачи, второй POST с этим идентификатором отдает
готовый результат. Забирать результат сразу нельзя, нужна пауза в доли секунды,
иначе приходит ошибка 500. Капчи на этих запросах нет, ключ не нужен.

Что дает запись: ИНН, ОГРН, полное и короткое наименование, субъект, основной
ОКВЭД с названием, статус и дату регистрации. Чего не дает: города, сайта и
контактов. Город добирается из ЕГРЮЛ по ИНН обычным пайплайном, сайт ищется
отдельным шагом.

Границы. Модуль только читает сервис. Один поиск это один запрос плюс один
забор результата, поэтому собирать больше двух страниц за раз не стоит: сервис
начинает отвечать ошибками.
"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

SEARCH_URL = "https://pb.nalog.ru/search-proc.json"
HOME_URL = "https://pb.nalog.ru/"
PAGE_SIZE = 50  # больше 50 сервис не принимает, проверено 22.11.2026
MAX_PAGES = 4
PAUSE_SECONDS = 0.4
# Сервис включает капчу по IP после серии запросов. Поэтому удачный ответ
# кладется на диск: повторный прогон по той же нише и субъекту не должен
# упираться в капчу и не должен ждать сеть.
CACHE_DIR = Path(__file__).resolve().parent.parent / "data" / "cache" / "fns"
CACHE_TTL = 7 * 24 * 60 * 60
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

# Сокращения субъектов, которые сервис отдает заглавными: «СВЕРДЛОВСКАЯ ОБЛ.».
_REGION_WORDS = (
    (r"\bобл\b\.?", "область"),
    (r"\bресп\b\.?", "республика"),
    (r"\bаобл\b\.?", "автономная область"),
    (r"\bао\b\.?", "автономный округ"),
)

# Служебные слова субъекта: с маленькой буквы, если стоят не первыми.
_REGION_SERVICE = {"область", "край", "республика", "город", "автономный", "округ"}


@dataclass
class FnsCompany:
    """Компания из Прозрачного бизнеса."""

    inn: str
    ogrn: str = ""
    name: str = ""
    short_name: str = ""
    region: str = ""
    okved: str = ""
    okved_name: str = ""
    status: str = ""
    registered: str = ""

    @property
    def title(self) -> str:
        """Короткое имя, если оно есть, иначе полное без ОПФ."""
        return self.short_name or self.name

    @property
    def is_active(self) -> bool:
        low = (self.status or "").lower()
        return "действ" in low


@dataclass
class FnsResult:
    """Итог одного поиска."""

    companies: list[FnsCompany] = field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = PAGE_SIZE
    has_more: bool = False
    error: str = ""
    from_cache: bool = False
    notes: list[str] = field(default_factory=list)


def clean_region(raw: str) -> str:
    """«СВЕРДЛОВСКАЯ ОБЛ.» в «Свердловская область»."""
    low = (raw or "").strip().rstrip(".").lower()
    if not low:
        return ""
    for pattern, full in _REGION_WORDS:
        low = re.sub(pattern, full, low)
    # «Г. МОСКВА» это Москва, а не «Город Москва»: в адресе субъекта «город»
    # перед названием столицы лишнее слово.
    low = re.sub(r"^г\s*\.?\s+", "", low)
    low = re.sub(r"\s+", " ", low).strip()
    words = []
    for index, word in enumerate(low.split(" ")):
        if index and word in _REGION_SERVICE:
            words.append(word)
        elif "-" in word:
            # «ханты-мансийский» это Ханты-Мансийский, а не Ханты-мансийский.
            words.append("-".join(part[:1].upper() + part[1:] for part in word.split("-")))
        else:
            words.append(word[:1].upper() + word[1:])
    return " ".join(words)


def clean_name(raw: str) -> str:
    """Полное наименование в читаемое: без ОПФ и кавычек."""
    text = (raw or "").strip()
    if not text:
        return ""
    text = re.sub(
        r"^(общество с ограниченной ответственностью|акционерное общество|"
        r"публичное акционерное общество|непубличное акционерное общество|"
        r"закрытое акционерное общество|открытое акционерное общество|"
        r"индивидуальный предприниматель)\s+",
        "",
        text,
        flags=re.IGNORECASE,
    )
    # Короткие формы вида «ООО "АИКС"»: аббревиатура и кавычки в карточке
    # мешают, человеку нужно название.
    text = re.sub(r"^(ООО|АО|ПАО|НАО|ЗАО|ОАО|ИП)\s+", "", text, flags=re.IGNORECASE)
    text = text.strip()
    for left, right in (('"', '"'), ("«", "»")):
        if len(text) > 2 and text.startswith(left) and text.endswith(right):
            text = text[1:-1].strip()
            break
    return text[:1].upper() + text[1:] if text else ""


def parse_rows(rows) -> list[FnsCompany]:
    """Разобрать список записей ответа. Мусор пропускается."""
    out: list[FnsCompany] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        inn = str(row.get("inn") or "").strip()
        if not inn:
            continue
        out.append(
            FnsCompany(
                inn=inn,
                ogrn=str(row.get("ogrn") or "").strip(),
                name=clean_name(row.get("namep") or ""),
                short_name=clean_name(row.get("namec") or ""),
                region=clean_region(row.get("regionname") or ""),
                okved=str(row.get("okved2main") or row.get("okved2") or "").strip(),
                okved_name=str(
                    row.get("okved2mainname") or row.get("okved2name") or ""
                ).strip(),
                status=str(row.get("sulst_name_ex") or "").strip(),
                registered=str(row.get("dtreg") or "").strip(),
            )
        )
    return out


def _session():
    """Сессия с прогревом: без cookie главной страницы сервис отвечает 500."""
    import requests  # локальный импорт: модуль должен импортироваться без сети

    session = requests.Session()
    session.get(HOME_URL, headers={"User-Agent": USER_AGENT}, timeout=25)
    return session


def build_form(
    region_code: str = "",
    okved: str = "",
    query: str = "",
    page: int = 1,
    page_size: int = PAGE_SIZE,
) -> dict:
    """Тело запроса поиска юрлиц.

    Обязательных полей нет: сервис требует хотя бы одно из трех, запрос,
    субъект или ОКВЭД. Пустые поля надо передавать, иначе форма не принимается.
    """
    size = min(max(int(page_size or PAGE_SIZE), 1), PAGE_SIZE)
    return {
        "mode": "search-ul",
        "queryAll": "",
        "queryUl": query or "",
        "okvedUl": okved or "",
        "okvedTypeUl": "",
        "regionUl": region_code or "",
        "statusUl": "",
        "isMspUl": "",
        "mspUl1": "1",
        "mspUl2": "1",
        "mspUl3": "1",
        "queryIp": "",
        "okvedIp": "",
        "okvedTypeIp": "",
        "regionIp": "",
        "statusIp": "",
        "isMspIp": "",
        "mspIp1": "1",
        "mspIp2": "1",
        "mspIp3": "1",
        "taxIp": "",
        "queryUpr": "",
        "uprType1": "1",
        "uprType0": "1",
        "queryRdl": "",
        "dateRdl": "",
        "queryOgr": "",
        "ogrUl": "",
        "ogrFl": "",
        "page": str(max(int(page or 1), 1)),
        "pageSize": str(size),
    }


def _wants_captcha(resp) -> bool:
    """Понять по телу отказа, что сервис требует картинку с цифрами."""
    try:
        body = resp.json()
    except Exception:  # noqa: BLE001 — тело может быть не JSON
        return False
    if not isinstance(body, dict):
        return False
    if body.get("captchaRequired"):
        return True
    errors = body.get("ERRORS") or {}
    if isinstance(errors, dict):
        return any("captcha" in str(key).lower() for key in errors)
    return False


def _ask(form: dict, session=None, timeout: int = 30) -> tuple[str, str]:
    """Первый шаг. Возвращает пару «идентификатор задачи, текст ошибки»."""
    import requests  # noqa: PLC0415

    own = session is None
    session = session or _session()
    try:
        resp = session.post(
            SEARCH_URL,
            data=form,
            headers={
                "User-Agent": USER_AGENT,
                "X-Requested-With": "XMLHttpRequest",
                "Referer": "https://pb.nalog.ru/search.html",
            },
            timeout=timeout,
        )
        if resp.status_code != 200:
            # 400 это почти всегда капча: сервис включает ее по IP после серии
            # запросов. Без разбора тела причина выглядела бы как «ответил 400»,
            # и человек не понял бы, что делать.
            if _wants_captcha(resp):
                return "", "сервис просит капчу, повторите позже"
            return "", f"сервис ответил {resp.status_code}"
        data = resp.json()
    except Exception as exc:  # noqa: BLE001 — сеть, JSON, что угодно
        return "", f"запрос не прошел: {exc}"
    finally:
        if own:
            session.close()
    if data.get("captchaRequired"):
        return "", "сервис просит капчу"
    task = str(data.get("id") or "")
    if not task:
        return "", "сервис не выдал идентификатор задачи"
    return task, ""


def _take(task: str, session=None, timeout: int = 40) -> tuple[dict, str]:
    """Второй шаг. Возвращает пару «ответ, текст ошибки»."""
    import requests  # noqa: PLC0415

    own = session is None
    session = session or _session()
    try:
        resp = session.post(
            SEARCH_URL,
            data={"id": task, "method": "get-response"},
            headers={
                "User-Agent": USER_AGENT,
                "X-Requested-With": "XMLHttpRequest",
                "Referer": "https://pb.nalog.ru/search.html",
            },
            timeout=timeout,
        )
        if resp.status_code != 200:
            return {}, f"результат не отдан, код {resp.status_code}"
        return resp.json(), ""
    except Exception as exc:  # noqa: BLE001
        return {}, f"результат не прочитан: {exc}"
    finally:
        if own:
            session.close()


def _cache_path(
    region_code: str, okved: str, query: str, page: int, page_size: int
) -> Path:
    """Имя файла кэша. Все части ключа нормализованы, чтобы не плодить копии."""
    def slug(value: str) -> str:
        text = re.sub(r"[^0-9a-zA-Zа-яА-Я._-]+", "-", (value or "").strip().lower())
        return text.strip("-") or "any"

    return CACHE_DIR / f"{slug(region_code)}__{slug(okved)}__{slug(query)}__{page}_{page_size}.json"


def read_cache(
    region_code: str, okved: str, query: str, page: int, page_size: int, ttl: int = CACHE_TTL
) -> dict | None:
    """Прочитать удачный ответ с диска. Просроченный и битый считаются пустыми.

    `ttl=0` означает «любой файл уже старый»: так кэш отключается точечно.
    """
    path = _cache_path(region_code, okved, query, page, page_size)
    if not path.exists():
        return None
    if (time.time() - path.stat().st_mtime) > ttl:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_cache(
    region_code: str, okved: str, query: str, page: int, page_size: int, payload: dict
) -> None:
    """Положить ответ на диск. Ошибка записи не должна ронять сбор."""
    path = _cache_path(region_code, okved, query, page, page_size)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        log.warning("кэш ФНС не записан: %s", exc)


def search(
    region_code: str = "",
    okved: str = "",
    query: str = "",
    page: int = 1,
    page_size: int = PAGE_SIZE,
    session=None,
    pause: float = PAUSE_SECONDS,
    use_cache: bool = True,
) -> FnsResult:
    """Одна страница поиска. Ошибки не пробрасываются, а кладутся в результат."""
    size = min(page_size or PAGE_SIZE, PAGE_SIZE)
    result = FnsResult(page=page, page_size=size)
    if not (region_code or okved or query):
        result.error = "нужен субъект, ОКВЭД или поисковый запрос"
        return result

    block = read_cache(region_code, okved, query, page, size) if use_cache else None
    from_cache = block is not None
    if block is None:
        own = session is None
        session = session or _session()
        try:
            task, error = _ask(build_form(region_code, okved, query, page, size), session)
            if error:
                result.error = error
                return result
            if pause:
                time.sleep(pause)
            data, error = _take(task, session)
            if error:
                result.error = error
                return result
        finally:
            if own:
                session.close()
        block = data.get("ul") if isinstance(data, dict) else None
        if not isinstance(block, dict):
            result.error = "в ответе нет раздела организаций"
            return result
        if use_cache:
            write_cache(region_code, okved, query, page, size, block)

    result.from_cache = from_cache
    result.companies = parse_rows(block.get("data"))
    try:
        result.total = int(float(block.get("rowCount") or 0))
    except (TypeError, ValueError):
        result.total = len(result.companies)
    result.has_more = bool(block.get("hasMore"))
    return result


def search_all(
    region_code: str = "",
    okveds: tuple[str, ...] | list[str] = (),
    query: str = "",
    limit: int = 50,
    pages: int = MAX_PAGES,
    session=None,
    pause: float = PAUSE_SECONDS,
    use_cache: bool = True,
) -> FnsResult:
    """Собрать пул: по одному ОКВЭД за раз, страницами, без дублей по ИНН.

    ОКВЭД перебираются по очереди, потому что сервис принимает только один код
    за запрос. Ниша «клининг» это три кода, значит три прохода.
    """
    result = FnsResult()
    seen: set[str] = set()
    codes = [code for code in (okveds or ()) if code] or [""]
    own = session is None
    session = session or _session()
    try:
        for code in codes:
            page = 1
            while page <= max(pages, 1):
                part = search(
                    region_code=region_code,
                    okved=code,
                    query=query,
                    page=page,
                    session=session,
                    pause=pause,
                    use_cache=use_cache,
                )
                if part.error:
                    result.notes.append(f"ОКВЭД {code or 'без кода'}: {part.error}")
                    break
                result.from_cache = result.from_cache or part.from_cache
                result.total = max(result.total, part.total)
                added = 0
                for company in part.companies:
                    if company.inn in seen:
                        continue
                    seen.add(company.inn)
                    result.companies.append(company)
                    added += 1
                    if len(result.companies) >= limit:
                        break
                if len(result.companies) >= limit:
                    break
                if not part.has_more or added == 0:
                    break
                page += 1
            if len(result.companies) >= limit:
                break
    finally:
        if own:
            session.close()

    if not result.companies and not result.notes:
        result.notes.append("в Прозрачном бизнесе не нашлось компаний по этим условиям")
    return result


def to_pairs(result: FnsResult):
    """Превратить найденное в пары «сигнал + профиль».

    Города сервис не отдает, поэтому в территорию идет субъект. Это честнее,
    чем подставлять город из формы: компания может быть из другого города той
    же области, а точный адрес все равно придет из ЕГРЮЛ по ИНН.
    """
    from .companies import ListSignal  # noqa: PLC0415 — цикл импортов
    from .hh import EmployerProfile  # noqa: PLC0415

    pairs = []
    for company in result.companies:
        signal = ListSignal(
            company=company.title,
            area=company.region,
            inn=company.inn,
            segment=company.okved_name,
            strength="registry",
        )
        profile = EmployerProfile(
            employer_id="",
            name=company.title,
            domain="",
            site_url="",
            industries=[company.okved_name] if company.okved_name else [],
        )
        pairs.append((signal, profile))
    return pairs
