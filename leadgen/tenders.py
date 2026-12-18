"""Контакты из закупок: единственный источник, где ЛПР опубликован сам.

Зачем это здесь. Все остальные каналы в системе — догадки или полуфабрикаты:
почта выводится по шаблону домена, Telegram ищется по ФИО среди однофамильцев,
личный телефон не публикует почти никто. Закупка устроена иначе: по закону
заказчик обязан указать ответственное должностное лицо, его почту и телефон.
Это не догадка и не обход сайта, это официальная публикация, и она проверяема
ссылкой на извещение.

Что даёт источник на живой выборке:

    44-ФЗ  ФИО полностью («Гобозова Дзерасса Джемаловна»), почта, телефон
    223-ФЗ фамилия с инициалами («Аслангераев С.А.»), почта, телефон

Почему 223-ФЗ важнее для продаж: по 44-ФЗ заказчики бюджетные, а по 223-ФЗ
закупаются госкомпании, ГАУ, МФЦ и корпорации с деньгами.

Две сложности, которые нельзя спрятать.

Первая: ЕИС (zakupki.gov.ru) не отвечает на запросы с датацентровых адресов,
TCP-соединение просто не устанавливается. Поэтому сбор идёт отдельной командой
(`tenders_fetch.py`) на машине с обычным доступом, а результат складывается в
JSON. Пайплайн читает файл и не знает, где именно его собрали. Это то же
решение, что с hh.ru и списком компаний.

Вторая: сертификат портала выдан центром «Russian Trusted Sub CA» Минцифры.
Этого корня нет ни в certifi, ни в хранилище сертификатов Windows, он есть
только в браузерах. Поэтому обычный `requests.get` падает с ошибкой проверки
сертификата, и это не блокировка и не сбой сети: сервер отвечает, но цепочку
проверить нечем. Решение: положить корневой сертификат в файл и указать его в
`TENDERS_CA_BUNDLE` или флагом `--ca-bundle`. Флаг `--insecure` отключает
проверку и печатает предупреждение: данные публичные и только читаются, но
подмену ответа такой режим не заметит.
"""
from __future__ import annotations

import html as html_module
import json
import logging
import os
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import requests

from .models import Channel, Evidence, Person
from .phones import extract_any, normalize_any
from .regions import city_of, resolve_region

log = logging.getLogger(__name__)

BASE = "https://zakupki.gov.ru"
SEARCH_URL = BASE + "/epz/order/extendedsearch/results.html"
NOTICE_44 = BASE + "/epz/order/notice/printForm/view.html?regNumber={}"
NOTICE_223 = BASE + "/223/purchase/public/purchase/info/common-info.html?regNumber={}"

# ЕИС закрывается от ботов: без браузерного UA отвечает 403 или пустой страницей.
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

# Значение, которым ЕИС помечает пустое поле. Это не данные.
_EMPTY_VALUES = {"информация отсутствует", "не указано", "-", "нет данных"}

# Одна страница выдачи. Меньше 10 не бывает, больше 100 ЕИС не отдаёт.
PAGE_SIZE = 10


@dataclass
class Notice:
    """Одна закупка. Поля — ровно то, что видно в карточке извещения."""

    reg_number: str
    law: str = "44"
    subject: str = ""
    customer: str = ""
    customer_inn: str = ""
    placement_org: str = ""
    contact_person: str = ""
    email: str = ""
    phone: str = ""
    address: str = ""
    price: float | None = None
    deadline: str = ""
    procedure: str = ""
    url: str = ""
    # Ниша, по которой извещение нашлось. Нужна для отбора в интерфейсе:
    # человек ищет «медицинское оборудование», а не «все закупки подряд».
    niche: str = ""
    # Регион и город разбираются из адреса. Без них фильтр по территории
    # не может работать, и выдача «Москва» начинается с Дагестана.
    region: str = ""
    city: str = ""

    def as_dict(self) -> dict:
        return asdict(self)

    @property
    def has_contact(self) -> bool:
        """Есть ли с кем связаться. Без этого закупка бесполезна как лид."""
        return bool(self.contact_person and (self.email or self.phone))

    @property
    def title(self) -> str:
        """Короткая подпись для отчёта и лога."""
        return f"{self.reg_number} · {self.customer or 'заказчик не указан'}"


def fill_geo(notice: Notice) -> Notice:
    """Достроить регион и город, если их нет.

    Нужно для файлов, собранных до появления этих полей: пересобирать закупки
    ради двух колонок не стоит, адрес в них уже лежит.
    """
    if not notice.region:
        notice.region = resolve_region(notice.address, notice.customer_inn)
    if not notice.city:
        notice.city = city_of(notice.address)
    return notice


# --------------------------------------------------------------------------
# Разбор страниц
# --------------------------------------------------------------------------
#
# Разбор идёт по видимому тексту, а не по CSS-классам. Причина простая: вёрстка
# ЕИС менялась трижды за два года, а раскладка «подпись, пустая строка,
# значение» держится. Классы ломаются молча, текст — нет: если подписи исчезли,
# парсер вернёт пустое поле, и это видно в проверке, а не превращается в мусор.


def _lines(html: str) -> list[str]:
    """Видимый текст страницы по строкам, без пустых строк."""
    if not html:
        return []
    body = re.sub(r"<script.*?</script>|<style.*?</style>", " ", html, flags=re.S | re.I)
    body = re.sub(r"<br\s*/?>|</(?:p|div|tr|li|h\d)>", "\n", body, flags=re.I)
    body = re.sub(r"<[^>]+>", " ", body)
    body = html_module.unescape(body).replace("\xa0", " ")
    out = []
    for line in body.split("\n"):
        line = re.sub(r"\s+", " ", line).strip()
        if line and line.lower() not in _EMPTY_VALUES:
            out.append(line)
    return out


def _value(lines: list[str], labels: list[str]) -> str:
    """Значение поля по подписи.

    Берётся первая строка, равная подписи, и следующая за ней непустая. Строгое
    равенство, а не вхождение: подпись «ИНН» иначе находится внутри «ИНН
    заказчика» и возвращает чужое значение.
    """
    for label in labels:
        needle = label.lower()
        for index, line in enumerate(lines):
            if line.lower() != needle:
                continue
            for follow in lines[index + 1:index + 3]:
                if follow.lower() in _EMPTY_VALUES:
                    break
                return follow
    return ""


def _price(raw: str) -> float | None:
    """Цена из «3680000.00 РОССИЙСКИЙ РУБЛЬ» и «17 360 000,04 ₽»."""
    if not raw:
        return None
    match = re.search(r"\d[\d\s.,]*", raw)
    if not match:
        return None
    digits = match.group(0).replace(" ", "").replace("\u00a0", "")
    # Разделитель дробной части: запятая, а точка в 44-ФЗ. Обе формы в живых
    # данных, поэтому решаем по последнему знаку.
    if "," in digits:
        digits = digits.replace(".", "").replace(",", ".")
    elif digits.count(".") > 1:
        digits = digits.replace(".", "")
    try:
        return float(digits)
    except ValueError:
        return None


def _clean_phone(raw: str) -> str:
    """Телефон из карточки. У 223-ФЗ он приходит с добавочным номером.

    Живые записи выглядят по-разному: «+78722511117 () 410» и
    «7 495 9886868 1085». Просто отрезать хвост нельзя: во втором случае
    добавочный отделен пробелом, и в номере оказывается 15 цифр. Поэтому номер
    ищется шаблоном (он же используется для телефонов с сайтов), а не режется
    по разделителю.
    """
    if not raw:
        return ""
    found = extract_any(raw)
    if found:
        return found[0]
    # Второй заход для записей, которые шаблон не узнает: «7-8672-303327» —
    # код города из четырех цифр и шестизначный местный номер. Отрезаем
    # добавочный по разделителю и проверяем правдоподобие.
    cut = re.split(r"\(|доб\.?|добавочный", raw, maxsplit=1, flags=re.I)[0]
    return normalize_any(cut)


def _inn(lines: list[str]) -> str:
    """ИНН заказчика. В 44-ФЗ он лежит в блоке требований заказчиков."""
    for index, line in enumerate(lines):
        if line.lower() != "инн":
            continue
        for follow in lines[index + 1:index + 3]:
            digits = re.sub(r"\D", "", follow)
            if len(digits) in (10, 12):
                return digits
    return ""


def _customer_44(lines: list[str]) -> str:
    """Настоящий заказчик, а не уполномоченный орган.

    В 44-ФЗ «Организация, осуществляющая размещение» часто уполномоченный орган
    региона, который только проводит процедуру. Сам заказчик идёт ниже, в блоке
    «Требования заказчиков» строкой «1 НАЗВАНИЕ».
    """
    for index, line in enumerate(lines):
        if line.lower() != "требования заказчиков":
            continue
        for follow in lines[index + 1:index + 4]:
            match = re.match(r"^\d+\s+(.+)$", follow)
            if match:
                return match.group(1).strip()
    return ""


def notice_url(reg_number: str, law: str = "44") -> str:
    template = NOTICE_223 if str(law) == "223" else NOTICE_44
    return template.format(reg_number)


def parse_notice(html: str, reg_number: str = "", law: str = "44") -> Notice:
    """Разобрать карточку извещения. Пустые поля остаются пустыми.

    Молча подставлять догадки нельзя: если поля нет, его нет. Иначе карточка
    выглядит полной и врёт про человека, которого в извещении не называли.
    """
    lines = _lines(html)
    notice = Notice(reg_number=reg_number, law=str(law))

    if not lines:
        return notice

    if notice.law == "223":
        notice.subject = _value(lines, ["Наименование закупки", "Объект закупки"])
        notice.customer = _value(lines, ["Заказчик"])
        notice.contact_person = _value(lines, ["Контактное лицо"])
        notice.phone = _clean_phone(_value(lines, ["Контактный телефон"]))
        notice.price = _price(_value(lines, ["Начальная цена"]))
        notice.deadline = _value(lines, ["Окончание подачи заявок"])
        notice.procedure = _value(lines, ["Способ осуществления закупки"])
        notice.reg_number = notice.reg_number or _value(lines, ["Реестровый номер извещения"])
    else:
        notice.subject = _value(lines, ["Наименование объекта закупки"])
        notice.placement_org = _value(lines, ["Организация, осуществляющая размещение"])
        notice.contact_person = _value(lines, ["Ответственное должностное лицо"])
        notice.phone = _clean_phone(_value(lines, ["Номер контактного телефона"]))
        notice.price = _price(_value(lines, ["Начальная (максимальная) цена контракта"]))
        notice.deadline = _value(lines, ["Дата и время окончания срока подачи заявок"])
        notice.procedure = _value(
            lines, ["Способ определения поставщика (подрядчика, исполнителя)"]
        )
        notice.reg_number = notice.reg_number or _value(lines, ["Номер извещения"])
        notice.customer = _customer_44(lines) or notice.placement_org

    notice.email = _value(lines, ["Адрес электронной почты"])
    if "@" not in notice.email:
        # В 223-ФЗ подпись иногда встречается дважды (в блоке заказчика и в
        # блоке контактов), и первый раз значение может быть пустым.
        notice.email = ""
    notice.address = _value(lines, ["Место нахождения", "Почтовый адрес"])
    notice.customer_inn = _inn(lines)
    notice.url = notice_url(notice.reg_number, notice.law)
    fill_geo(notice)
    return notice


def parse_search(html: str) -> list[str]:
    """Номера извещений со страницы выдачи, в порядке появления.

    Ссылки берутся в двух формах: 44-ФЗ даёт `printForm/view.html?regNumber=`,
    223-ФЗ — `223/purchase/public/purchase/info/common-info.html?regNumber=`.
    """
    out: list[str] = []
    for match in re.finditer(r"regNumber=(\d{9,25})", html or ""):
        number = match.group(1)
        if number not in out:
            out.append(number)
    return out


def search_url(query: str, law: str = "44", page: int = 1, region: str = "") -> str:
    """Адрес выдачи. `fz44` и `fz223` — взаимоисключающие флаги ЕИС."""
    from urllib.parse import quote, urlencode

    params = {
        "searchString": query,
        "morphology": "on",
        "pageNumber": str(page),
        "sortDirection": "false",
        "recordsPerPage": f"_{PAGE_SIZE}",
        "fz223" if str(law) == "223" else "fz44": "on",
    }
    if region:
        params["af"] = "on"
        params["ca"] = "on"
        params["region"] = region
    return f"{SEARCH_URL}?{urlencode(params, quote_via=quote)}"


# --------------------------------------------------------------------------
# Сеть
# --------------------------------------------------------------------------


def ca_bundle() -> str:
    """Файл с корневым сертификатом Минцифры, если он задан."""
    return os.environ.get("TENDERS_CA_BUNDLE", "").strip()


def _verify_arg(verify: bool):
    """Что передать в requests: путь к корню, True или False."""
    if verify is False:
        return False
    bundle = ca_bundle()
    return bundle or True


def _get(url: str, timeout: int = 25, verify: bool = True) -> str:
    """Скачать страницу. Ошибка сети — пустая строка, а не исключение.

    Прогон на сотне закупок не должен падать из-за одной недоступной карточки:
    остальные девять девяносто девять при этом годны.
    """
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": USER_AGENT, "Accept-Language": "ru-RU,ru;q=0.9"},
            timeout=timeout,
            verify=_verify_arg(verify),
        )
    except requests.exceptions.SSLError:
        log.warning(
            "закупки: сертификат портала не проверяется доступными корнями. "
            "Укажите TENDERS_CA_BUNDLE с корнем Минцифры или запустите с --insecure"
        )
        return ""
    except requests.RequestException as exc:
        log.info("закупки: %s не скачался (%s)", url, type(exc).__name__)
        return ""
    if resp.status_code != 200:
        log.info("закупки: %s ответил %s", url, resp.status_code)
        return ""
    return resp.text


def fetch(
    query: str,
    law: str = "44",
    pages: int = 1,
    delay: float = 1.5,
    limit: int = 0,
    region: str = "",
    timeout: int = 25,
    verify: bool = True,
) -> list[Notice]:
    """Собрать закупки по запросу: выдача, потом карточки.

    Пауза между запросами обязательна и не косметическая: ЕИС отвечает 403 на
    серию частых запросов с одного адреса, и после этого недоступен несколько
    минут. Одна закупка в полторы секунды — это 2400 в час, чего хватает.
    """
    numbers: list[str] = []
    for page in range(1, max(1, pages) + 1):
        html = _get(
            search_url(query, law=law, page=page, region=region),
            timeout=timeout,
            verify=verify,
        )
        found = parse_search(html)
        if not found:
            log.info("закупки: страница %s пуста, останавливаюсь", page)
            break
        for number in found:
            if number not in numbers:
                numbers.append(number)
        if limit and len(numbers) >= limit:
            numbers = numbers[:limit]
            break
        time.sleep(delay)

    out: list[Notice] = []
    for index, number in enumerate(numbers, start=1):
        html = _get(notice_url(number, law), timeout=timeout, verify=verify)
        notice = parse_notice(html, reg_number=number, law=law)
        if not notice.reg_number:
            notice.reg_number = number
        notice.niche = query
        out.append(notice)
        log.info("закупки: [%s/%s] %s", index, len(numbers), notice.title)
        if index < len(numbers):
            time.sleep(delay)
    return out


# --------------------------------------------------------------------------
# Хранение и связь с пайплайном
# --------------------------------------------------------------------------


def save(path: str | Path, notices: list[Notice]) -> Path:
    """Записать собранное. JSON, а не CSV: цена и пустые поля не любят CSV."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "collected_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(notices),
        "notices": [n.as_dict() for n in notices],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load(path: str | Path) -> list[Notice]:
    """Прочитать собранное. Нет файла — пустой список, а не исключение."""
    path = Path(path)
    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.warning("закупки: файл %s не читается (%s)", path, exc)
        return []
    rows = payload.get("notices") if isinstance(payload, dict) else payload
    out: list[Notice] = []
    for row in rows or []:
        if not isinstance(row, dict) or not row.get("reg_number"):
            continue
        known = {f for f in Notice.__dataclass_fields__}
        out.append(fill_geo(Notice(**{k: v for k, v in row.items() if k in known})))
    return out


def unique_customers(notices: list[Notice]) -> list[Notice]:
    """По одной закупке на заказчика.

    Один МФЦ публикует десять извещений в месяц. Для продаж это один лид, а не
    десять: обзванивать один и тот же отдел десять раз — это не покрытие, а
    видимость покрытия. Берётся закупка с самым полным контактом.
    """
    best: dict[str, Notice] = {}
    for notice in notices:
        key = notice.customer_inn or notice.customer.strip().lower()
        if not key:
            key = notice.reg_number
        current = best.get(key)
        if current is None or _contact_weight(notice) > _contact_weight(current):
            best[key] = notice
    return list(best.values())


def _contact_weight(notice: Notice) -> int:
    """Насколько полон контакт. ФИО целиком ценнее инициалов."""
    weight = 0
    if notice.email:
        weight += 2
    if notice.phone:
        weight += 2
    if notice.contact_person:
        weight += 1
    words = len([w for w in notice.contact_person.split() if len(w) > 1])
    if words >= 3:
        weight += 2
    return weight


def to_channels(notice: Notice) -> list[Channel]:
    """Каналы из извещения. Сила 3: это официальная публикация, не догадка."""
    out: list[Channel] = []
    note = f"извещение {notice.reg_number}, {notice.law}-ФЗ"
    today = time.strftime("%Y-%m-%d")
    if notice.email:
        out.append(Channel(
            kind="email", value=notice.email, source_kind="tender",
            source_url=notice.url, is_valid=True, strength=3, check_note=note,
            found_at=today, last_checked_at=today,
        ))
    if notice.phone:
        out.append(Channel(
            kind="phone", value=notice.phone, source_kind="tender",
            source_url=notice.url, is_valid=True, strength=3, check_note=note,
            found_at=today, last_checked_at=today,
        ))
    return out


def to_person(notice: Notice) -> Person | None:
    """Человек из извещения. None, если ФИО не указано.

    Роль не выдумывается: в извещении написано «ответственное должностное
    лицо», и это не коммерческий директор. Ставим ровно то, что написано.
    """
    if not notice.contact_person:
        return None
    return Person(
        full_name=notice.contact_person,
        role="ответственное лицо по закупке",
        role_class="influencer",
        company=notice.customer,
        evidence=[Evidence(
            source_kind="tender",
            url=notice.url,
            quote=f"{notice.subject[:120]} · {notice.contact_person}",
        )],
        channels=to_channels(notice),
    )


def attach(resolution, notice: Notice) -> bool:
    """Добавить контакты извещения в готовый резолв. True, если что-то добавлено.

    Правило слияния одно: если пайплайн уже нашёл человека, а фамилия в
    извещении совпадает, каналы добавляются к нему. Если человек не найден
    вовсе, извещение его и создаёт. Если фамилии разные, второй человек не
    подставляется: в резолве одно место, и подмена одного человека другим хуже,
    чем пустая карточка.
    """
    channels = to_channels(notice)
    if not channels:
        return False

    if resolution.person is None:
        person = to_person(notice)
        if person is None:
            # Есть почта и телефон, но нет ФИО: каналы уровня компании.
            resolution.company_channels.extend(channels)
            resolution.reasons.append(
                f"закупка {notice.reg_number}: почта и телефон заказчика без ФИО"
            )
            return True
        resolution.person = person
        resolution.channels.extend(channels)
        resolution.reasons.append(
            f"ЛПР из извещения {notice.reg_number} ({notice.law}-ФЗ)"
        )
        return True

    known = _surname(resolution.person.full_name)
    found = _surname(notice.contact_person)
    if known and found and known == found:
        resolution.channels.extend(channels)
        resolution.person.evidence.append(Evidence(
            source_kind="tender",
            url=notice.url,
            quote=f"{notice.contact_person} · {notice.subject[:100]}",
        ))
        resolution.reasons.append(f"контакты сверены с извещением {notice.reg_number}")
        return True

    # Фамилии разные: контакт закупки не подменяет найденного человека, но и не
    # выбрасывается. Он идёт как точка входа уровня компании с пометкой.
    for channel in channels:
        channel.check_note = (
            f"извещение {notice.reg_number}: {notice.contact_person or 'без ФИО'}, "
            "другое лицо"
        )
    resolution.company_channels.extend(channels)
    resolution.reasons.append(
        f"закупка {notice.reg_number}: контакт закупки не совпал с найденным человеком"
    )
    return True


def _surname(full_name: str) -> str:
    parts = [p for p in re.split(r"\s+", (full_name or "").strip()) if p]
    return parts[0].lower().replace("ё", "е") if parts else ""


# --------------------------------------------------------------------------
# Сигнал для прогона
# --------------------------------------------------------------------------


@dataclass
class TenderSignal:
    """Сигнал из закупки. Поля совпадают с HiringSignal и ListSignal.

    Смысл сигнала здесь другой, чем у найма: закупка говорит не «компания
    растет», а «у компании есть бюджет и названное ответственное лицо».
    Для продажи это сильнее, чем вакансия.
    """

    company: str
    area: str = ""
    roles: list[str] = field(default_factory=list)
    vacancies: int = 0
    total_open: int | None = None
    trigger_share: float | None = None
    strength: str = "tender"
    employer_id: str = ""
    published_at: str = ""
    sample_vacancy_url: str = ""
    site: str = ""
    inn: str = ""
    segment: str = ""
    address: str = ""
    notice: Notice | None = None


def to_signals(notices: list[Notice]) -> list[TenderSignal]:
    """Закупки в сигналы прогона."""
    out: list[TenderSignal] = []
    for notice in notices:
        out.append(TenderSignal(
            company=notice.customer or notice.placement_org or notice.reg_number,
            # Город, а если его нет, регион. Это поле потом становится городом
            # компании в базе, и по нему работает фильтр по территории.
            area=notice.city or notice.region,
            roles=[],
            strength="tender",
            sample_vacancy_url=notice.url,
            inn=notice.customer_inn,
            segment=notice.subject[:120],
            address=notice.address,
            notice=notice,
        ))
    return out


def build_resolution(notice: Notice, cfg: dict):
    """Резолв из одной закупки, без обхода сайта.

    Пайплайн здесь не нужен и вреден: у заказчика из ЕИС нет домена, обходить
    нечего, а поиск людей по ФИО дал бы однофамильцев. Все нужные факты уже
    в извещении, поэтому резолв собирается напрямую, а оценка считается той же
    функцией, что и везде: иначе у этого источника была бы своя шкала.
    """
    from .models import Company, Resolution
    from .resolve import score_person, verdict_for

    company = Company(
        name=notice.customer or notice.placement_org,
        site="",
        inn=notice.customer_inn,
        segment=notice.subject[:120],
    )
    person = to_person(notice)
    resolution = Resolution(
        company=company,
        person=person,
        channels=[],
        score=0.0,
        verdict="unknown",
    )

    if person is not None:
        resolution.channels.extend(person.channels)
        resolution.score, resolution.sources_agree, reasons = score_person(person, cfg)
        resolution.verdict = verdict_for(resolution.score, cfg)
        resolution.reasons.extend(reasons)
        resolution.reasons.append(
            f"контакт опубликован заказчиком в извещении {notice.reg_number} ({notice.law}-ФЗ)"
        )
        if notice.deadline:
            resolution.reasons.append(f"срок подачи заявок: {notice.deadline}")
    else:
        resolution.company_channels.extend(to_channels(notice))
        resolution.reasons.append(
            f"в извещении {notice.reg_number} нет ФИО, только общие контакты заказчика"
        )
    return resolution


# Ссылка на извещение в карточке лида хранится как url вакансии/сигнала, и
# номер закупки в ней единственное, что связывает строку таблицы с извещением.
# Поэтому разбор номера живет здесь, а не в веб-слое: его надо проверять тестом.
_REG_NUMBER = re.compile(r"regNumber=(\d+)")


def card_index(notices: list[Notice]) -> dict[str, dict]:
    """Номер извещения → поля, которые показывает карточка лида."""
    index: dict[str, dict] = {}
    for notice in notices:
        index[str(notice.reg_number)] = {
            "reg_number": notice.reg_number,
            "law": notice.law,
            "subject": notice.subject,
            "customer": notice.customer,
            "customer_inn": notice.customer_inn,
            "price": notice.price,
            "deadline": notice.deadline,
            "procedure": notice.procedure,
            "url": notice.url,
            "niche": notice.niche,
            "region": notice.region,
            "city": notice.city,
            "address": notice.address,
            "email": notice.email,
            "phone": notice.phone,
            "contact_person": notice.contact_person,
        }
    return index


def reg_number_of(url: str) -> str:
    """Номер закупки из ссылки. Пустая строка, если ссылка не на извещение."""
    found = _REG_NUMBER.search(url or "")
    return found.group(1) if found else ""


def attach_notice(row: dict, index: dict[str, dict]) -> dict:
    """Подставить извещение в строку лида. Нет файла или ссылки — строку не трогаем."""
    if not index:
        return row
    notice = index.get(reg_number_of(row.get("vacancy_url") or ""))
    if notice:
        row["notice"] = notice
    return row
