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


def load_list(path: str | Path) -> list[tuple[ListSignal, EmployerProfile]]:
    """Прочитать CSV и собрать пары «сигнал + профиль».

    Колонки: name, site, inn, city, segment. Обязательна только name.
    Домен берётся из site: без него пайплайну нечего обходить.
    """
    path = Path(path)
    if not path.exists():
        return []

    out: list[tuple[ListSignal, EmployerProfile]] = []
    with open(path, encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            name = (row.get("name") or "").strip()
            if not name:
                continue
            site = (row.get("site") or "").strip()
            signal = ListSignal(
                company=name,
                area=(row.get("city") or "").strip(),
                site=site,
                inn=(row.get("inn") or "").strip(),
                segment=(row.get("segment") or "").strip(),
                roles=[(row.get("roles") or "").strip()] if row.get("roles") else [],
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
