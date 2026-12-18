"""Компании из списка — когда сигнальный источник недоступен.

hh.ru отдаёт 451 с зарубежного IP (проверено с немецкого VPS), а Superjob и
каталоги вроде rusprofile отвечают капчей или 403: дата-центровые адреса у них
в чёрном списке. Поэтому на VPS сигнальный шаг заменён готовым списком.

Список — это не понижение качества, а честная граница: все шаги после него
(обход сайта, юрлицо по ИНН, соцсети, поиск людей в Telegram) работают как
обычно и дают тот же результат. Меняется только то, откуда взялись компании.
"""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from pathlib import Path

from .hh import EmployerProfile


@dataclass
class ListSignal:
    """Сигнал из списка. Поля совпадают с HiringSignal, чтобы не менять store."""

    company: str
    area: str = ""
    roles: list[str] = field(default_factory=list)
    vacancies: int = 0
    total_open: int | None = None
    trigger_share: float | None = None
    strength: str = "list"
    employer_id: str = ""
    published_at: str = ""
    sample_vacancy_url: str = ""
    site: str = ""
    inn: str = ""
    segment: str = ""
    # Исходные контакты из загруженной базы (выгрузка Контура и т.п.).
    # Раньше терялись при импорте — теперь доходят до карточки как каналы.
    phones: list[str] = field(default_factory=list)
    emails: list[str] = field(default_factory=list)
    director: str = ""
    director_post: str = ""
    ogrn: str = ""
    region: str = ""
    address: str = ""
    legal_name: str = ""


def _stems(query: str) -> list[str]:
    """Основы слов запроса: от четырех букв, по пять символов.

    Пять символов, а не слово целиком, потому что «логистика» должно совпадать
    и с «Логистик», и с «логистические». Морфологию не разбираем: для отбора
    по нише этого достаточно.
    """
    words = re.split(r"[^0-9a-zа-я]+", (query or "").lower())
    return [word[:5] for word in words if len(word) >= 4]


def filter_by_query(
    pairs: list[tuple[ListSignal, EmployerProfile]], query: str
) -> list[tuple[ListSignal, EmployerProfile]]:
    """Оставить из списка только компании под запрос.

    Раньше запрос не применялся вовсе: человек писал «логистика», выбирал
    источник «Список компаний» и получал первые строки файла, где лежат
    дизайн-студии и IT. В подписи прогона стояла логистика, в таблице
    агентства, и это читалось как поломка поиска.

    Пустой запрос возвращает весь список: «покажи мой файл целиком» это
    законный сценарий, и отбирать там нечего.
    """
    stems = _stems(query)
    if not stems:
        return list(pairs)

    out: list[tuple[ListSignal, EmployerProfile]] = []
    for pair in pairs:
        signal, profile = pair
        haystack = " ".join(
            [
                signal.company or "",
                signal.segment or "",
                signal.area or "",
                " ".join(profile.industries or []),
            ]
        ).lower()
        if any(stem in haystack for stem in stems):
            out.append(pair)
    return out


# Варианты названий колонок: у Контура, DaData и самодельных списков они
# разные. Сравнение без регистра и по точному имени — этого достаточно.
_PHONE_COLS = ("phone", "phones", "телефон", "телефоны", "тел", "тел.")
_EMAIL_COLS = ("email", "emails", "e-mail", "mail", "почта", "почта компании")
_DIRECTOR_COLS = ("director", "director_name", "руководитель", "фио", "фио руководителя")
_POST_COLS = ("director_post", "post", "должность")
_OGRN_COLS = ("ogrn", "огрн")
_REGION_COLS = ("region", "регион")
_ADDRESS_COLS = ("address", "адрес", "юридический адрес", "юр. адрес", "юр адрес")
_LEGAL_COLS = ("legal_name", "юрлицо", "юр. лицо", "наименование", "наименование юрлица")
_NAME_COLS = ("name", "название", "компания", "наименование компании", "название компании")
_SITE_COLS = ("site", "сайт", "website", "url", "домен")
_INN_COLS = ("inn", "инн")
_CITY_COLS = ("city", "город")
_SEGMENT_COLS = ("segment", "отрасль", "сфера", "ниша", "okved", "оквэд")


def _pick(row: dict, names: tuple[str, ...]) -> str:
    lower = {str(k).strip().lower(): v for k, v in row.items()}
    for name in names:
        value = lower.get(name)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _split_multi(value: str) -> list[str]:
    return [part.strip() for part in re.split(r"[;,\n]+", value or "") if part.strip()]


def load_list(path: str | Path) -> list[tuple[ListSignal, EmployerProfile]]:
    """Прочитать CSV и собрать пары «сигнал + профиль».

    Колонки: name, site, inn, city, segment + необязательные исходные контакты
    (phone/phones, email/emails, director, director_post, ogrn, region, address,
    legal_name). Обязательна только name. Домен берётся из site: без него
    пайплайну нечего обходить.
    """
    path = Path(path)
    if not path.exists():
        return []

    out: list[tuple[ListSignal, EmployerProfile]] = []
    with open(path, encoding="utf-8-sig", newline="") as handle:
        first_line = handle.readline()
        delimiter = max((";", "\t", ","), key=first_line.count) if first_line.strip() else ","
        handle.seek(0)
        for row in csv.DictReader(handle, delimiter=delimiter):
            name = _pick(row, _NAME_COLS)
            if not name:
                continue
            site = _pick(row, _SITE_COLS)
            site = site.replace("https://", "").replace("http://", "").strip("/")
            signal = ListSignal(
                company=name,
                area=_pick(row, _CITY_COLS) or _pick(row, _REGION_COLS),
                site=site,
                inn=_pick(row, _INN_COLS),
                segment=_pick(row, _SEGMENT_COLS),
                roles=[(row.get("roles") or "").strip()] if row.get("roles") else [],
                phones=_split_multi(_pick(row, _PHONE_COLS)),
                emails=_split_multi(_pick(row, _EMAIL_COLS)),
                director=_pick(row, _DIRECTOR_COLS),
                director_post=_pick(row, _POST_COLS),
                ogrn=_pick(row, _OGRN_COLS),
                region=_pick(row, _REGION_COLS),
                address=_pick(row, _ADDRESS_COLS),
                legal_name=_pick(row, _LEGAL_COLS),
            )
            profile = EmployerProfile(
                employer_id="",
                name=name,
                domain=site,
                site_url=f"https://{site}" if site else "",
                industries=[signal.segment] if signal.segment else [],
            )
            out.append((signal, profile))
    return out
