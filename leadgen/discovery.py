"""Поиск компаний по нише и территории: домены из веб-выдачи.

Зачем. До этого слоя компанию можно было взять только из готового файла или из
вакансий. То есть система разбирала тех, кого уже дали, и не умела найти пул
сама. Это главный разрыв между продуктом и прототипом.

Что делает. Берет запросы из портрета клиента, ищет их в вебе, вытаскивает из
выдачи домены и отсеивает то, что компанией не является: агрегаторы, каталоги,
маркетплейсы, справочники, соцсети, новости. Остаток идет в обычный пайплайн:
обход сайта, юрлицо по ИНН, контакты.

Чего не делает. Не выдумывает компании и не считает найденное подтвержденным.
Домен из выдачи это кандидат, а не клиент: он еще не прошел ни проверку сайта,
ни отсев по стоп-признакам.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import urlparse

# Домены, которые никогда не являются искомой компанией: каталоги, агрегаторы,
# справочники, маркетплейсы, соцсети, новости, файлы. Список ведется по факту
# попаданий в выдачу, а не «на всякий случай»: каждая запись здесь это
# кандидат, который иначе съел бы запрос на обход сайта.
AGGREGATORS = {
    # вакансии и объявления
    "hh.ru", "rabota.ru", "superjob.ru", "avito.ru", "youla.ru", "irr.ru",
    "zarplata.ru", "gorodrabot.ru", "trud.com", "jcat.ru", "careerist.ru",
    # маркетплейсы и каталоги товаров
    "ozon.ru", "wildberries.ru", "market.yandex.ru", "tiu.ru", "pulscen.ru",
    "satu.ru", "regmarkets.ru", "cataloxy.ru", "blizko.ru", "orgpage.ru",
    "spr.ru", "yell.ru", "zoon.ru", "flamp.ru", "2gis.ru", "tomato.ru",
    # юрлица и финансы
    "rusprofile.ru", "list-org.com", "audit-it.ru", "zachestnyibiznes.ru",
    "spark-interfax.ru", "kontur.ru", "nalog.ru", "egrul.nalog.ru",
    "sbis.ru", "banki.ru", "rbc.ru", "forbes.ru", "kommersant.ru",
    # закупки
    "zakupki.gov.ru", "roseltorg.ru", "sberbank-ast.ru", "rts-tender.ru",
    "etp-ets.ru", "b2b-center.ru", "fabrikant.ru", "zakupki.kontur.ru",
    # соцсети и медиа
    "vk.com", "ok.ru", "youtube.com", "rutube.ru", "dzen.ru", "t.me",
    "telegram.me", "facebook.com", "instagram.com", "linkedin.com",
    "twitter.com", "x.com", "habr.com", "vc.ru", "pikabu.ru", "livejournal.com",
    # справочные и карты
    "wikipedia.org", "yandex.ru", "google.com", "mail.ru", "rambler.ru",
    "bing.com", "duckduckgo.com", "cy-pr.com", "similarweb.com",
    # файлы и прочее
    "youtube-nocookie.com", "apple.com", "microsoft.com", "adobe.com",
}

# Хвосты, по которым домен узнается как поддомен агрегатора.
AGGREGATOR_SUFFIXES = (
    ".avito.ru", ".hh.ru", ".2gis.ru", ".vk.com", ".yandex.ru", ".google.com",
    ".ozon.ru", ".wildberries.ru", ".rusprofile.ru", ".zakupki.gov.ru",
)

# Расширения файлов: в выдаче попадаются pdf и doc, это не сайт компании.
FILE_SUFFIXES = (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".zip")


@dataclass
class Candidate:
    """Компания, найденная в вебе. Еще не проверенная."""

    name: str
    site: str
    query: str = ""
    evidence: str = ""
    snippet: str = ""

    def as_row(self) -> dict:
        return {
            "name": self.name,
            "site": self.site,
            "query": self.query,
            "evidence": self.evidence,
            "snippet": self.snippet,
        }


@dataclass
class DiscoveryResult:
    """Итог поиска: что нашли, что отсеяли и почему."""

    candidates: list[Candidate] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def as_view(self) -> dict:
        return {
            "found": len(self.candidates),
            "rejected": len(self.rejected),
            "queries": list(self.queries),
            "notes": list(self.notes),
            "candidates": [item.as_row() for item in self.candidates],
            "rejected_examples": self.rejected[:10],
        }


def domain_of(url: str) -> str:
    """Домен без схемы, www и пути. Пустая строка, если это не http-ссылка."""
    if not url:
        return ""
    low = url.strip().lower()
    # Почта, телефон и скрипты это не сайт компании. Без этой проверки
    # `mailto:info@firma.ru` давал домен «mailto:info@firma.ru» и попадал в базу.
    if low.startswith(("mailto:", "tel:", "javascript:", "data:", "#")):
        return ""
    parsed = urlparse(url if "://" in url else f"http://{url}")
    if parsed.scheme and parsed.scheme not in ("http", "https"):
        return ""
    host = (parsed.netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host


def is_aggregator(domain: str) -> bool:
    """Это каталог, а не компания."""
    if not domain:
        return True
    if domain in AGGREGATORS:
        return True
    if any(domain.endswith(suffix) for suffix in AGGREGATOR_SUFFIXES):
        return True
    if domain.endswith(FILE_SUFFIXES):
        return True
    return False


# Хвосты заголовков выдачи, которые к названию компании не относятся.
_TITLE_TAILS = (
    "официальный сайт", "главная страница", "главная", "контакты", "услуги",
    "прайс-лист", "о компании", "каталог", "интернет-магазин", "сайт компании",
)


def is_file_url(url: str) -> bool:
    """Ссылка ведет на файл, а не на страницу сайта.

    Расширение проверяется по пути, а не по домену: `pro-uborka.ru/price.pdf`
    это прайс-лист, и обходить его как сайт компании бессмысленно.
    """
    path = urlparse(url if "://" in url else f"http://{url}").path.lower()
    return path.endswith(FILE_SUFFIXES)


def name_from(title: str, domain: str) -> str:
    """Название компании из заголовка страницы.

    Заголовки в выдаче почти всегда составные: «Клининговая компания Чисто —
    уборка офисов в Екатеринбурге». Берем первую часть до разделителя и
    чистим служебные хвосты. Если ничего не осталось, отдаем домен: пустое имя
    в карточке хуже, чем адрес сайта.
    """
    text = (title or "").strip()
    for separator in (" — ", " – ", " | ", " - ", " :: ", ": "):
        if separator in text:
            text = text.split(separator)[0]
            break
    text = text.strip(" .,:;-—–|")
    low = text.lower()
    for tail in _TITLE_TAILS:
        if low.endswith(tail):
            text = text[: -len(tail)].strip(" .,:;-—–|")
            low = text.lower()
    if len(text) < 3:
        return domain
    return text


def from_results(results: list[dict], query: str = "") -> tuple[list[Candidate], list[dict]]:
    """Разобрать выдачу на кандидатов и отсеянные ссылки с причиной.

    Чистая функция: ни сети, ни состояния. Поэтому ее и проверяют тесты, а
    живой поиск остается тонкой оберткой.
    """
    found: list[Candidate] = []
    rejected: list[dict] = []
    seen: set[str] = set()

    for item in results or []:
        url = (item.get("url") or "").strip()
        domain = domain_of(url)
        title = (item.get("title") or "").strip()
        snippet = (item.get("snippet") or "").strip()

        if not domain:
            rejected.append({"url": url, "why": "не ссылка"})
            continue
        if is_file_url(url):
            rejected.append({"url": url, "why": "ссылка на файл, а не на сайт"})
            continue
        if is_aggregator(domain):
            rejected.append({"url": url, "why": f"агрегатор или каталог: {domain}"})
            continue
        if domain in seen:
            rejected.append({"url": url, "why": "домен уже есть в выдаче"})
            continue

        seen.add(domain)
        found.append(
            Candidate(
                name=name_from(title, domain),
                site=domain,
                query=query,
                evidence=url,
                snippet=snippet,
            )
        )
    return found, rejected


def queries_for(portrait, region: str = "", city: str = "", limit: int = 6) -> list[str]:
    """Запросы для поиска компаний из портрета и территории.

    Территория добавляется к каждому запросу, потому что «клининговая компания»
    без города дает федеральные сети и статьи, а не местных заказчиков.
    """
    base = list(getattr(portrait, "search_queries", lambda: [])() or [])
    if not base:
        return []
    where = city or region
    out: list[str] = []
    for query in base:
        out.append(f"{query} {where}".strip() if where else query)
    return out[:limit]


def discover(
    queries: list[str],
    limit: int = 20,
    per_query: int = 8,
    searcher=None,
) -> DiscoveryResult:
    """Найти компании по списку запросов.

    `searcher` подменяется в тестах. Живой поиск возвращает пустой список не
    потому, что «ничего нет», а потому что бэкенд не пустил, и это разные
    факты: результат говорит об этом отдельной строкой в notes.
    """
    result = DiscoveryResult(queries=list(queries))
    if not queries:
        result.notes.append("нет запросов: сначала нужен портрет клиента")
        return result

    if searcher is None:
        from . import websearch as searcher  # noqa: PLC0415 — цикл импортов

    seen: set[str] = set()
    empty_queries = 0
    for query in queries:
        try:
            hits = searcher.search(query, limit=per_query) or []
        except Exception as exc:  # noqa: BLE001 — чужой поиск, любой сбой
            result.notes.append(f"поиск по «{query}» упал: {exc}")
            continue
        if not hits:
            empty_queries += 1
            continue
        found, rejected = from_results(hits, query)
        result.rejected.extend(rejected)
        for candidate in found:
            if candidate.site in seen:
                continue
            seen.add(candidate.site)
            result.candidates.append(candidate)
            if len(result.candidates) >= limit:
                break
        if len(result.candidates) >= limit:
            break

    if not result.candidates:
        if empty_queries == len(queries):
            result.notes.append(
                "поиск не дал выдачи ни по одному запросу: бэкенд не пустил "
                "или запросы слишком узкие"
            )
        else:
            result.notes.append(
                "в выдаче только каталоги и агрегаторы: расширьте запросы"
            )
    return result


def to_pairs(result: DiscoveryResult):
    """Превратить найденное в пары «сигнал + профиль», как у остальных источников.

    Формат совпадает с `companies.load_list`, чтобы прогон не знал разницы
    между компанией из файла и компанией из поиска.
    """
    from .companies import ListSignal  # noqa: PLC0415 — цикл импортов
    from .hh import EmployerProfile  # noqa: PLC0415

    pairs = []
    for candidate in result.candidates:
        signal = ListSignal(
            company=candidate.name,
            site=candidate.site,
            roles=[],
            strength="web",
            segment=candidate.query,
        )
        profile = EmployerProfile(
            employer_id="",
            name=candidate.name,
            domain=candidate.site,
            site_url=f"https://{candidate.site}",
            industries=[candidate.query] if candidate.query else [],
        )
        pairs.append((signal, profile))
    return pairs
