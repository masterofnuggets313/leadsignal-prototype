"""Источники данных о юрлице — точка, через которую подключаются новые API.

Зачем отдельный слой. Пайплайну нужны три вещи: найти юрлицо по ИНН, найти
его по названию и получить руководителя. Как именно это сделано — DaData,
Контур.Фокус, СПАРК или собственный кэш — пайплайн знать не должен. Иначе
каждый новый сервис правит `sources.py`, `pipeline.py` и отчёт, и через
полгода в коде четыре копии одной логики.

Контракт намеренно маленький:

    name                     — короткое имя для логов и конфига
    available()              — настроен ли доступ (ключ, токен, адрес)
    by_inn(inn)              — точный поиск, единственный надёжный путь
    suggest(query, city, n)  — поиск по названию, отдаёт кандидатов
    source_url(party)        — ссылка-доказательство для карточки

Подбор единственного кандидата (`pick_best`) здесь не живёт: это общая
эвристика, одинаковая для любого источника, и она остаётся в `dadata.py`.
"""
from __future__ import annotations

import logging
import os
from typing import Protocol

from . import dadata
from .dadata import Party

log = logging.getLogger(__name__)


class PartyProvider(Protocol):
    """Минимальный контракт источника юрлиц."""

    name: str

    def available(self) -> bool: ...

    def by_inn(self, inn: str) -> Party | None: ...

    def suggest(self, query: str, city: str = "", count: int = 5) -> list[Party]: ...

    def source_url(self, party: Party) -> str: ...


class DadataProvider:
    """DaData Suggests API — единственный источник, который в прототипе реально
    работает: отдаёт и юрлицо, и руководителя, и ИНН."""

    name = "dadata"

    def available(self) -> bool:
        return dadata.available()

    def by_inn(self, inn: str) -> Party | None:
        return dadata.by_inn(inn)

    def suggest(self, query: str, city: str = "", count: int = 5) -> list[Party]:
        return dadata.suggest(query, city=city, count=count)

    def source_url(self, party: Party) -> str:
        return f"https://dadata.ru/{party.inn}"


class KonturProvider:
    """Контур.Фокус — заготовка, а не реализация.

    У Фокуса другой контракт: POST на `/api3/company`, токен в заголовке,
    ответ в формате `company`, а руководитель лежит в `managers`. Писать это
    вслепую без доступа — значит получить код, который «есть», но не работает
    и при этом выглядит рабочим. Поэтому здесь описано только то, что нужно
    заполнить, а остальное (разбор ответа, ретраи, лимиты) уже принимает
    `EgrulSource`.

    Что нужно, чтобы включить:
      1. ключ доступа Фокуса в `KONTUR_API_KEY`;
      2. реализовать `by_inn` и `suggest` по документации;
      3. в `config.yaml` поставить `sources.egrul: kontur`.

    Пока ключа нет, `available()` возвращает False, и источник честно
    пропускается — прогон не падает.
    """

    name = "kontur"

    def __init__(self) -> None:
        self.key = os.environ.get("KONTUR_API_KEY", "").strip()
        self.base = os.environ.get(
            "KONTUR_API_URL", "https://focus-api.kontur.ru/api3"
        ).rstrip("/")

    def available(self) -> bool:
        return bool(self.key)

    def by_inn(self, inn: str) -> Party | None:
        if not self.available():
            log.info("kontur: нет KONTUR_API_KEY — источник пропущен")
            return None
        raise NotImplementedError(
            "Контур.Фокус: контракт описан в leadgen/providers.py, реализация не написана. "
            "Нужен ключ доступа и разбор ответа /api3/company."
        )

    def suggest(self, query: str, city: str = "", count: int = 5) -> list[Party]:
        if not self.available():
            return []
        raise NotImplementedError(
            "Контур.Фокус: поиск по названию не реализован (см. leadgen/providers.py)."
        )

    def source_url(self, party: Party) -> str:
        return f"https://focus.kontur.ru/entity?query={party.inn}"


_PROVIDERS: dict[str, type] = {
    "dadata": DadataProvider,
    "kontur": KonturProvider,
}


def build_provider(mode: str) -> PartyProvider | None:
    """Собрать источник по имени из конфига.

    Возвращает None для `fixture` и `off` — ими управляет сам EgrulSource.
    Неизвестное имя тоже даёт None: лучше работать на фикстурах, чем упасть
    на опечатке в конфиге.
    """
    name = (mode or "").strip().lower()
    # `live` — старое значение, означавшее «нужен настоящий API». Оставляем
    # совместимость: раньше оно молча уходило в фикстуры.
    if name == "live":
        log.warning("egrul: режим 'live' устарел, используй 'kontur' или 'dadata'")
        return None
    factory = _PROVIDERS.get(name)
    if factory is None:
        return None
    return factory()
