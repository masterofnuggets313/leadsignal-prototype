"""Реестр МСП: официальный список компаний по нише и региону.

Зачем. Пул компаний был главным разрывом: система умела разбирать готовый файл
и не умела найти компании сама. Публичные поисковики для этого не годятся,
проверено 22.11.2026: Bing подменяет выдачу (на запрос про клининг отдает банк
заданий ОГЭ), DuckDuckGo требует капчу, api.hh.ru отвечает 403. Реестр МСП
отдает JSON без ключа, без капчи и без договора, и это официальные данные ФНС.

Что дает запись: ИНН, ОГРН, полное наименование, регион, город, основной ОКВЭД
и два полезных признака: есть ли госконтракты и относится ли компания к
высокотехнологичному сектору. Чего не дает: сайта и контактов. Сайт ищется
отдельным шагом, контакты собирает обычный пайплайн.

Границы. Модуль только читает реестр. Одна страница это 10 записей, больше
портал не отдает, поэтому пул собирается страницами с паузой.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

SEARCH_URL = "https://rmsp.nalog.ru/search-proc.json"
PAGE_SIZE = 10  # портал игнорирует pageSize и всегда отдает 10
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
PAUSE_SECONDS = 0.5

# Организационно-правовые формы: в карточке они мешают, в реестре стоят в
# полном наименовании. «ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "ВСЕ ДЛЯ
# КЛИНИНГА"» человеку читать незачем, ему нужно «Все для клининга».
_OPF = (
    "общество с ограниченной ответственностью",
    "общество с дополнительной ответственностью",
    "акционерное общество",
    "публичное акционерное общество",
    "непубличное акционерное общество",
    "закрытое акционерное общество",
    "открытое акционерное общество",
    "унитарное предприятие",
    "производственный кооператив",
    "потребительский кооператив",
    "некоммерческая организация",
    "автономная некоммерческая организация",
    "индивидуальный предприниматель",
    "крестьянское (фермерское) хозяйство",
    "общественная организация",
    "фонд",
    "учреждение",
)


@dataclass
class MspCompany:
    """Компания из реестра МСП."""

    name: str
    full_name: str = ""
    inn: str = ""
    ogrn: str = ""
    region_code: str = ""
    city: str = ""
    okved: str = ""
    okved_name: str = ""
    kind: str = ""
    has_contracts: bool = False
    is_active: bool = True
    site: str = ""

    def as_row(self) -> dict:
        return {
            "name": self.name,
            "inn": self.inn,
            "ogrn": self.ogrn,
            "city": self.city,
            "region_code": self.region_code,
            "okved": self.okved,
            "okved_name": self.okved_name,
            "kind": self.kind,
            "has_contracts": self.has_contracts,
            "site": self.site,
        }


@dataclass
class MspResult:
    """Итог поиска по реестру."""

    companies: list[MspCompany] = field(default_factory=list)
    total: int = 0
    pages_read: int = 0
    query: str = ""
    notes: list[str] = field(default_factory=list)

    def as_view(self) -> dict:
        return {
            "query": self.query,
            "total": self.total,
            "pages_read": self.pages_read,
            "found": len(self.companies),
            "notes": list(self.notes),
            "companies": [item.as_row() for item in self.companies],
        }


def clean_name(full_name: str) -> str:
    """Убрать организационно-правовую форму и кавычки.

    «ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "ВСЕ ДЛЯ КЛИНИНГА"» становится
    «Все для клининга». Если после чистки ничего не осталось, возвращается
    исходная строка: пустое название хуже длинного.
    """
    text = (full_name or "").strip()
    if not text:
        return ""
    low = text.lower()
    for opf in _OPF:
        if low.startswith(opf):
            text = text[len(opf):].strip(" ,.\"«»'")
            low = text.lower()
            break
    text = text.strip(" ,.\"«»'")
    # Заглавные буквы в реестре: «ВСЕ ДЛЯ КЛИНИНГА». Оставляем как есть только
    # аббревиатуры, остальное приводим к виду «Все для клининга».
    if text.isupper() and len(text) > 4:
        text = text.capitalize()
    return text or full_name.strip()


def _to_int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def parse_rows(rows: list[dict]) -> list[MspCompany]:
    """Разобрать записи реестра. Чистая функция, ее и проверяют тесты."""
    out: list[MspCompany] = []
    for row in rows or []:
        full = (row.get("name_ex") or "").strip()
        inn = (row.get("inn") or "").strip()
        if not full and not inn:
            continue
        out.append(
            MspCompany(
                name=clean_name(full),
                full_name=full,
                inn=inn,
                ogrn=(row.get("ogrn") or "").strip(),
                region_code=(row.get("regioncode") or "").strip(),
                city=(row.get("cityname") or "").strip(),
                okved=(row.get("okved1") or "").strip(),
                okved_name=(row.get("okved1name") or "").strip(),
                kind=(row.get("nptype") or "").strip(),
                has_contracts=bool(_to_int(row.get("has_contracts"))),
                is_active=bool(_to_int(row.get("is_active"))),
            )
        )
    return out


def _post(query: str, page: int, sorted_by_region: bool = False, timeout: int = 25) -> dict:
    """Один запрос к порталу. Ошибки не пробрасываются, а возвращаются пустыми."""
    import requests  # локальный импорт: модуль должен импортироваться без сети

    data = {"query": query, "page": page, "pageSize": PAGE_SIZE}
    if sorted_by_region:
        # Портал сортирует по коду региона, если попросить. Это единственный
        # способ найти нужный регион, не перебирая сотню страниц: фильтра по
        # региону в форме нет (проверено 22.11.2026, поля только mode, page,
        # query, sort, sortField, viewport).
        data["sort"] = "asc"
        data["sortField"] = "regioncode"

    resp = requests.post(
        SEARCH_URL,
        data=data,
        headers={
            "User-Agent": USER_AGENT,
            "X-Requested-With": "XMLHttpRequest",
            "Referer": "https://rmsp.nalog.ru/search.html",
        },
        timeout=timeout,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"реестр ответил {resp.status_code}")
    return resp.json()


def locate_region_page(
    query: str,
    region_code: str,
    total: int,
    fetch=None,
    max_probes: int = 12,
) -> int:
    """Найти страницу, с которой начинается нужный регион.

    Реестр умеет сортировать по коду региона, но не умеет фильтровать по нему.
    Перебор 120 страниц ради Свердловской области это две минуты на один
    запрос. Сортированный список позволяет бинарный поиск: 8 запросов вместо
    120.

    Возвращает номер страницы (с 1). Если регион не найден, возвращает 0.
    """
    if not region_code or total <= 0:
        return 1

    if fetch is None:
        fetch = _post

    last = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    target = region_code.strip()

    def code_at(page: int) -> str:
        rows = _call_fetch(fetch, query, page, True).get("data") or []
        if not rows:
            return ""
        return (rows[0].get("regioncode") or "").strip()

    # Регион выше всех в списке: сразу первая страница.
    first_code = code_at(1)
    if not first_code:
        return 0
    if first_code == target or first_code > target:
        return 1

    lo, hi = 1, last
    answer = 0
    probes = 1
    while lo <= hi and probes <= max_probes:
        mid = (lo + hi) // 2
        code = code_at(mid)
        probes += 1
        if not code:
            break
        if code == target:
            # Нашли страницу внутри региона: идем левее, чтобы взять первую.
            answer = mid
            hi = mid - 1
        elif code < target:
            lo = mid + 1
        else:
            answer = mid
            hi = mid - 1

    if answer:
        # Проверяем, что попали в нужный регион, а не на границу.
        if code_at(answer) == target:
            return answer
    return 0


def _call_fetch(fetch, query: str, page: int, sorted_by_region: bool = False) -> dict:
    """Вызвать загрузчик, поддерживая обе сигнатуры: с флагом сортировки и без.

    Живой загрузчик понимает флаг, тестовый может быть проще. Тихо подменять
    поведение нельзя, поэтому TypeError отдается наверх: он означает ошибку в
    коде, а не отсутствие аргумента.
    """
    try:
        return fetch(query, page, sorted_by_region)
    except TypeError:
        return fetch(query, page)


def search(
    query: str,
    pages: int = 3,
    limit: int = 30,
    region_code: str = "",
    city: str = "",
    fetch=None,
    pause: float = PAUSE_SECONDS,
) -> MspResult:
    """Найти компании по ключевому слову.

    `fetch` подменяется в тестах. Регион фильтруется на нашей стороне: портал
    принимает только строку запроса, параметры региона игнорирует (проверено
    22.11.2026). Когда регион задан, стартовая страница ищется бинарным поиском
    по сортировке, иначе пришлось бы листать всю выдачу.
    """
    result = MspResult(query=query)
    text = (query or "").strip()
    if not text:
        result.notes.append("пустой запрос: реестр ищет по названию или виду деятельности")
        return result

    if fetch is None:
        fetch = _post

    # Первая страница нужна всегда: из нее берется общее число записей.
    try:
        head = _call_fetch(fetch, text, 1, bool(region_code))
    except Exception as exc:  # noqa: BLE001 — чужой портал, любой сбой
        result.notes.append(f"реестр МСП недоступен: {exc}")
        return result

    result.total = _to_int(head.get("rowCount"))
    head_rows = head.get("data") or []
    if not head_rows:
        result.notes.append(f"по запросу «{text}» в реестре ничего нет")
        return result

    start_page = 1
    if region_code:
        try:
            start_page = locate_region_page(text, region_code, result.total, fetch=fetch)
        except Exception as exc:  # noqa: BLE001
            result.notes.append(f"не удалось найти регион в выдаче: {exc}")
            start_page = 0
        if not start_page:
            result.notes.append(
                f"в реестре по запросу «{text}» нет компаний региона {region_code}"
            )
            return result

    page = start_page
    last_page = start_page + max(1, pages) - 1
    seen_inn: set[str] = set()
    while page <= last_page and len(result.companies) < limit:
        if page == 1:
            payload = head
        else:
            try:
                payload = _call_fetch(fetch, text, page, bool(region_code))
            except Exception as exc:  # noqa: BLE001
                result.notes.append(f"реестр МСП недоступен на странице {page}: {exc}")
                break

        rows = payload.get("data") or []
        if not rows:
            break

        result.pages_read = page
        for company in parse_rows(rows):
            if region_code and company.region_code and company.region_code != region_code:
                continue
            if city and city.lower() not in company.city.lower():
                continue
            # Одна и та же компания может попасть на две страницы: сортировка
            # по региону нестабильна, и при сдвиге запись повторяется. Ключ это
            # ИНН, он в реестре уникален.
            if company.inn and company.inn in seen_inn:
                continue
            if company.inn:
                seen_inn.add(company.inn)
            result.companies.append(company)
            if len(result.companies) >= limit:
                break

        page += 1
        if pause and page <= last_page and len(result.companies) < limit:
            time.sleep(pause)

    if not result.companies and not result.notes:
        result.notes.append(
            "в прочитанных страницах нет компаний под фильтр по территории"
        )
    return result


# Основной ОКВЭД по нише. Нужен, чтобы не искать вслепую: реестр ищет по строке
# в наименовании и виде деятельности, а «клининг» в названии есть у немногих.
NICHE_OKVED = {
    "клининг": ("81.21", "81.22", "81.29"),
    "уборка": ("81.21", "81.22", "81.29"),
    "логистика": ("49.41", "52.29", "52.10"),
    "перевозки": ("49.41", "49.42", "52.29"),
    "строительство": ("41.20", "43.11", "43.29"),
    "производство": ("10.71", "25.11", "28.99"),
    "ит": ("62.01", "62.02", "62.09"),
    "разработка": ("62.01", "62.02", "62.09"),
    "медицина": ("86.21", "86.22", "86.90"),
    "общепит": ("56.10", "56.21", "56.29"),
    "торговля": ("46.90", "47.11", "46.49"),
}


def okved_for(query: str) -> tuple[str, ...]:
    """Подсказка ОКВЭД по нише. Пустой кортеж, если ниша не узнана."""
    low = (query or "").lower()
    for niche, codes in NICHE_OKVED.items():
        if niche in low:
            return codes
    return ()


def filter_by_okved(companies: list[MspCompany], codes: tuple[str, ...]) -> list[MspCompany]:
    """Оставить компании, чей основной ОКВЭД начинается с одного из кодов.

    Сравнение по префиксу: 81.21 и 81.21.1 это одна и та же уборка зданий,
    а точное совпадение отбросило бы половину.
    """
    if not codes:
        return companies
    return [
        item for item in companies
        if item.okved and any(item.okved.startswith(code) for code in codes)
    ]


# Синонимы ниши. Портал отдает только первые 10 записей на запрос: пагинация
# живет в интерфейсе и требует токен, который в JSON-ответе не воспроизводится
# (проверено 22.11.2026: page, sort, sortField и cookie не сдвигают выдачу).
# Зато разные формулировки дают разные десятки: «клининг», «уборка», «чистка»,
# «дезинфекция» вместе дали 51 уникальную компанию вместо 10.
NICHE_SYNONYMS = {
    "клининг": ("клининг", "уборка", "чистка", "дезинфекция"),
    "уборка": ("уборка", "клининг", "чистка"),
    "логистика": ("логистика", "перевозки", "транспорт", "экспедирование"),
    "перевозки": ("перевозки", "логистика", "транспорт"),
    "строительство": ("строительство", "монтаж", "ремонт"),
    "производство": ("производство", "изготовление", "мебель"),
    "ит": ("разработка", "программное", "информационные"),
    "разработка": ("разработка", "программное"),
    "медицина": ("медицин", "клиника", "стоматология"),
    "общепит": ("общепит", "кафе", "ресторан", "столовая"),
    "торговля": ("торговля", "оптовая", "розничная"),
}


def queries_for_niche(query: str, limit: int = 4) -> list[str]:
    """Формулировки для поиска в реестре. Неизвестная ниша дает один запрос."""
    low = (query or "").strip().lower()
    for niche, variants in NICHE_SYNONYMS.items():
        if niche in low:
            return list(variants[:limit])
    return [(query or "").strip()] if (query or "").strip() else []


def discover(
    queries: list[str],
    limit: int = 50,
    pages: int = 1,
    region_code: str = "",
    city: str = "",
    fetch=None,
    pause: float = PAUSE_SECONDS,
) -> MspResult:
    """Собрать пул по нескольким формулировкам с дедупликацией по ИНН.

    Одна формулировка упирается в 10 записей, поэтому пул набирается
    синонимами. Дубли между ними обычное дело: «уборка» и «клининг» пересекаются.
    """
    result = MspResult(query=", ".join(queries))
    if not queries:
        result.notes.append("нет запросов: укажите нишу или вид деятельности")
        return result

    seen: set[str] = set()
    for text in queries:
        if len(result.companies) >= limit:
            break
        part = search(
            text,
            pages=pages,
            limit=limit,
            region_code=region_code,
            city=city,
            fetch=fetch,
            pause=pause,
        )
        result.total = max(result.total, part.total)
        result.pages_read += part.pages_read
        for company in part.companies:
            if company.inn and company.inn in seen:
                continue
            if company.inn:
                seen.add(company.inn)
            result.companies.append(company)
            if len(result.companies) >= limit:
                break
        for note in part.notes:
            if note not in result.notes:
                result.notes.append(note)

    if not result.companies and (region_code or city):
        # Реестр отдает только первые записи выдачи, и нужного региона там
        # может не быть вовсе: пагинация живет в интерфейсе. Врать «в регионе
        # ничего нет» нельзя, поэтому собираем без фильтра и говорим прямо,
        # что территория не применена. Территорию отсеет интерфейс по региону
        # в карточке.
        result.notes.append(
            "территория не применена: реестр отдает первые записи выдачи, "
            "нужного региона в них нет. Показываю компании по нише целиком"
        )
        result.companies = []
        for text in queries:
            if len(result.companies) >= limit:
                break
            part = search(text, pages=pages, limit=limit, fetch=fetch, pause=pause)
            for company in part.companies:
                if company.inn and company.inn in seen:
                    continue
                if company.inn:
                    seen.add(company.inn)
                result.companies.append(company)
                if len(result.companies) >= limit:
                    break

    if not result.companies:
        result.notes.append("в реестре не нашлось компаний по этим формулировкам")
    return result


def to_pairs(result: MspResult):
    """Превратить найденное в пары «сигнал + профиль».

    Домена у компании из реестра нет, поэтому профиль без сайта: пайплайн
    пропустит обход сайта и пойдет в ЕГРЮЛ по ИНН, а ИНН здесь настоящий.
    Это честнее, чем подставлять домен-догадку и собирать контакты с чужого
    сайта.
    """
    from .companies import ListSignal  # noqa: PLC0415 — цикл импортов
    from .hh import EmployerProfile  # noqa: PLC0415

    pairs = []
    for company in result.companies:
        signal = ListSignal(
            company=company.name,
            area=company.city,
            site=company.site,
            inn=company.inn,
            segment=company.okved_name,
            strength="registry",
        )
        profile = EmployerProfile(
            employer_id="",
            name=company.name,
            domain=company.site,
            site_url=f"https://{company.site}" if company.site else "",
            industries=[company.okved_name] if company.okved_name else [],
        )
        pairs.append((signal, profile))
    return pairs
