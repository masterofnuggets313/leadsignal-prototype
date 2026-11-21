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

# Официальный сервис ФНС: единственная ссылка по юрлицу, которая не умирает.
# Карточки компании по прямому адресу там нет, поэтому ИНН показывается рядом.
EGRUL_SEARCH_URL = "https://egrul.nalog.ru/index.html"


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
        # Публичной карточки компании по ИНН у DaData нет: `https://dadata.ru/<ИНН>`
        # отдает 404. Такая ссылка попадала в «Доказательства» и вела в пустоту,
        # а это худший вид доказательства: выглядит проверяемым и не проверяется.
        # Данные приходят из ЕГРЮЛ, поэтому ведем в официальный сервис ФНС.
        # Точной ссылки на юрлицо там нет (поиск работает только формой), зато
        # ИНН стоит рядом текстом и вставляется в поле за секунду.
        return EGRUL_SEARCH_URL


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


# --------------------------------------------------------------------------
# Контакты людей: личный телефон и рабочая почта
# --------------------------------------------------------------------------
#
# Отдельный контракт, а не продолжение PartyProvider. PartyProvider отвечает
# на вопрос «что это за юрлицо», и его ответ публичен и бесплатен. Здесь —
# «как связаться с конкретным человеком», и это единственные данные в системе,
# за которые нужно платить и которые нельзя получить обходом сайта.
#
# Без этого слоя потолок покрытия — 13% компаний с рабочим каналом: сайт даёт
# общий телефон и отдел продаж, но не личный номер коммерческого директора.
# Пока провайдер не подключён, пайплайн честно пишет в отчёт, что его нет,
# и не притворяется, что контакт «не найден» по вине человека.


class ContactProvider(Protocol):
    """Минимальный контракт источника личных контактов."""

    name: str

    def available(self) -> tuple[bool, str]:
        """(готов, причина). Причина нужна для отчёта, когда не готов."""
        ...

    def find_person(self, company, person) -> list:  # list[Channel]
        ...


class DadataContactsProvider:
    """DaData «Подбор персоналии» — платный продукт, нужен отдельный токен.

    Реализация не написана намеренно. У DaData несколько разных API с разными
    эндпоинтами и тарифами, и писать разбор ответа по памяти — значит получить
    код, который выглядит рабочим и молча возвращает пустоту. Хуже: он будет
    писать в карточку «контактов нет», и это будет ложь о человеке, а не об
    интеграции.

    Что нужно, чтобы включить:
      1. договор и токен «Подбора персоналии» в `DADATA_CONTACTS_TOKEN`;
      2. заполнить `find_person` по документации: ФИО + компания → телефоны,
         почта, соцсети, с указанием, что именно вернул провайдер;
      3. в `config.yaml` поставить `contacts.provider: dadata`.
    """

    name = "dadata"

    def __init__(self) -> None:
        self.token = os.environ.get("DADATA_CONTACTS_TOKEN", "").strip()

    def available(self) -> tuple[bool, str]:
        if not self.token:
            return False, "нет DADATA_CONTACTS_TOKEN (платный продукт «Подбор персоналии»)"
        return True, "токен задан, реализация разбора ответа не написана"

    def find_person(self, company, person) -> list:
        ready, why = self.available()
        if not ready:
            log.info("контакты: провайдер dadata недоступен — %s", why)
            return []
        raise NotImplementedError(
            "DaData «Подбор персоналии»: контракт описан в leadgen/providers.py, "
            "разбор ответа не написан. Нужен токен и документация по эндпоинту."
        )


class KonturContactsProvider:
    """Контур.Компас — второй вариант того же класса данных."""

    name = "kontur"

    def __init__(self) -> None:
        self.key = os.environ.get("KONTUR_API_KEY", "").strip()

    def available(self) -> tuple[bool, str]:
        if not self.key:
            return False, "нет KONTUR_API_KEY"
        return True, "ключ задан, реализация разбора ответа не написана"

    def find_person(self, company, person) -> list:
        ready, why = self.available()
        if not ready:
            log.info("контакты: провайдер kontur недоступен — %s", why)
            return []
        raise NotImplementedError(
            "Контур.Компас: контракт описан в leadgen/providers.py, реализация не написана."
        )


_CONTACT_PROVIDERS: dict[str, type] = {
    "dadata": DadataContactsProvider,
    "kontur": KonturContactsProvider,
}


def build_contact_provider(mode: str) -> ContactProvider | None:
    """Собрать источник личных контактов. `off` и неизвестное имя — None."""
    name = (mode or "").strip().lower()
    if name in ("", "off", "none", "fixture"):
        return None
    factory = _CONTACT_PROVIDERS.get(name)
    if factory is None:
        log.warning("contacts: неизвестный провайдер %r — контакты людей не ищутся", mode)
        return None
    return factory()


def contacts_status(mode: str) -> tuple[bool, str]:
    """Готов ли поиск личных контактов. Для отчёта и лога прогона."""
    provider = build_contact_provider(mode)
    if provider is None:
        return False, "провайдер личных контактов не выбран (contacts.provider: off)"
    return provider.available()
