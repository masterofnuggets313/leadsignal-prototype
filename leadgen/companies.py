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
    sample_vacancy_url: str = ""
    site: str = ""
    inn: str = ""
    segment: str = ""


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
