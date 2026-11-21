"""ВКонтакте как источник ЛПР: поиск людей по компании и должности.

Зачем отдельный источник. VK — единственная крупная русская сеть, которая
отдает поиск людей по названию компании и должности машинно, через открытый
API. У VK в профиле есть поля `career` (список мест работы с должностями) и
`occupation` (текущее место). Это не догадка по логину: человек сам заполнил,
где работает, и API возвращает это как структуру, а не как текст страницы.

Что важно знать до включения:

  * `users.search` работает только с ключом доступа ПОЛЬЗОВАТЕЛЯ. Сервисный
    ключ приложения не подходит: метод отвечает ошибкой авторизации. Значит,
    нужен вход в аккаунт, и это единственный шаг, который нельзя сделать без
    человека.
  * Пустое `q` при заполненных `company` и `position` VK принимает не всегда.
    Поэтому поиск по компании пробуется отдельно, и если VK отвечает ошибкой
    параметров, это пишется в причину, а не выдается за «не найдено».
  * Лимит — около трех запросов в секунду. Превышение дает ошибку 6, и она
    обрабатывается паузой, а не повтором в цикле.

Проверено: набор параметров и состав полей по документации dev.vk.com/ru/method
/users.search, коды ошибок по dev.vk.com/ru/reference/errors. Живые ответы не
проверялись: без ключа доступа их не получить, и делать вид, что проверено,
нельзя. Первый живой прогон покажет, какие поля VK реально заполняет.
"""
from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass, field

import requests

from .models import Channel
from .normalize import translit

log = logging.getLogger(__name__)

API = "https://api.vk.com/method"
VERSION = "5.199"

# Только те поля, которые нужны для опознания человека и компании. Каждое
# лишнее поле — это лишний вес ответа и лишний повод для VK отказать.
FIELDS = "city,occupation,career,contacts,domain,sex,bdate,verified"

# Около трех запросов в секунду. Пауза выдерживается между вызовами, а не
# после ошибки: так до ошибки 6 дело обычно не доходит.
MIN_GAP = 0.34

_LAST_CALL = 0.0

# Ошибки VK, которые надо различать. Смешивать их нельзя: «ключ неверный» и
# «слишком часто» требуют противоположных действий.
ERROR_AUTH = 5
ERROR_RATE = 6
ERROR_ACCESS = 15
ERROR_LIMIT = 29
ERROR_PARAM = 100

_ERROR_TEXT = {
    ERROR_AUTH: "ключ доступа не принят (нужен ключ пользователя, не сервисный)",
    ERROR_RATE: "слишком частые запросы, VK ограничил скорость",
    ERROR_ACCESS: "доступ запрещен: профиль скрыт настройками приватности",
    ERROR_LIMIT: "исчерпан лимит запросов к VK",
    ERROR_PARAM: "VK счел параметры поиска неверными",
}


class VkError(RuntimeError):
    """Ответ VK с ошибкой. Текст пригоден для карточки, а не для лога."""

    def __init__(self, code: int, message: str = "") -> None:
        self.code = int(code)
        self.reason = _ERROR_TEXT.get(self.code, message or "ошибка VK")
        super().__init__(f"VK {self.code}: {self.reason}")


def token() -> str:
    return os.environ.get("VK_ACCESS_TOKEN", "").strip()


def available() -> tuple[bool, str]:
    """Готов ли источник. Причина нужна для отчета, когда не готов."""
    if not token():
        return False, (
            "нет VK_ACCESS_TOKEN: нужен ключ доступа пользователя "
            "(сервисный ключ приложения метод users.search не принимает)"
        )
    return True, "ключ задан"


@dataclass
class VkProfile:
    """Профиль из выдачи `users.search`."""

    id: str
    first_name: str = ""
    last_name: str = ""
    domain: str = ""
    city: str = ""
    position: str = ""
    companies: list[str] = field(default_factory=list)
    mobile: str = ""
    verified: bool = False

    @property
    def full_name(self) -> str:
        return f"{self.last_name} {self.first_name}".strip()

    @property
    def url(self) -> str:
        handle = self.domain or f"id{self.id}"
        return f"https://vk.com/{handle}"


def _call(method: str, timeout: int = 15, **params) -> dict:
    """Вызвать метод VK. Ошибка VK — исключение, сеть — тоже.

    Возвращается только содержимое `response`. Обертка `{"response": ...}`
    одинакова у всех методов, и разбирать ее в каждом вызывающем — это пять
    копий одной строки.
    """
    global _LAST_CALL
    ready, why = available()
    if not ready:
        raise VkError(ERROR_AUTH, why)

    payload = dict(params)
    payload["access_token"] = token()
    payload["v"] = VERSION

    gap = MIN_GAP - (time.monotonic() - _LAST_CALL)
    if gap > 0:
        time.sleep(gap)

    try:
        resp = requests.get(f"{API}/{method}", params=payload, timeout=timeout)
    finally:
        _LAST_CALL = time.monotonic()

    try:
        data = resp.json()
    except ValueError:
        raise VkError(0, f"VK вернул не JSON (код {resp.status_code})") from None

    if isinstance(data, dict) and data.get("error"):
        error = data["error"]
        raise VkError(error.get("error_code", 0), error.get("error_msg", ""))
    return data.get("response") or {}


def _profile(item: dict) -> VkProfile:
    """Собрать профиль из ответа VK. Отсутствующие поля — пустые, не None."""
    career = item.get("career") or []
    companies: list[str] = []
    for job in career:
        name = (job.get("company") or "").strip()
        if name and name not in companies:
            companies.append(name)
    occupation = item.get("occupation") or {}
    position = (occupation.get("name") or "").strip() if occupation.get("type") == "work" else ""
    contacts = item.get("contacts") or {}
    return VkProfile(
        id=str(item.get("id", "")),
        first_name=(item.get("first_name") or "").strip(),
        last_name=(item.get("last_name") or "").strip(),
        domain=(item.get("domain") or "").strip(),
        city=((item.get("city") or {}).get("title") or "").strip(),
        position=position,
        companies=companies,
        mobile=(contacts.get("mobile_phone") or "").strip(),
        verified=bool(item.get("verified")),
    )


def search_people(
    query: str = "",
    company: str = "",
    position: str = "",
    city_id: int = 0,
    count: int = 20,
    timeout: int = 15,
) -> list[VkProfile]:
    """Найти людей. Пустая выдача — пустой список, ошибка VK — исключение.

    `company` и `position` — фильтры VK по названию компании и должности. Они
    и есть главная ценность: можно спросить «кто в этой компании коммерческий
    директор», не зная фамилии.
    """
    params: dict = {"fields": FIELDS, "count": max(1, min(int(count), 100))}
    if query:
        params["q"] = query
    if company:
        params["company"] = company
    if position:
        params["position"] = position
    if city_id:
        params["city"] = int(city_id)

    response = _call("users.search", timeout=timeout, **params)
    return [_profile(item) for item in (response.get("items") or [])]


def _probe(text: str) -> str:
    return re.sub(r"[^a-zа-я0-9]", "", (text or "").lower().replace("ё", "е"))


def _token_hit(profile: VkProfile, token_text: str) -> bool:
    """Есть ли слово из ФИО в имени профиля, с учетом транслита."""
    probe = _probe(profile.full_name)
    if not probe:
        return False
    latin = _probe(translit(token_text))
    if _probe(token_text) and _probe(token_text) in probe:
        return True
    return bool(latin) and len(latin) >= 4 and latin in probe


def match_person(
    profile: VkProfile, full_name: str, company_name: str = "", domain: str = ""
) -> tuple[int, str]:
    """Насколько профиль похож на нужного человека.

    Возвращает (сила, пояснение). Сила 2 — совпали фамилия и компания, это
    канал, по которому можно писать. Сила 1 — совпало только ФИО: такой профиль
    показывается с пометкой, потому что однофамильцев в VK много. Сила 0 —
    не подходит.

    Фамилия обязательна: по одному имени «Сергей» находится тысяча человек.
    """
    parts = [p for p in re.split(r"\s+", (full_name or "").strip()) if len(p) >= 3]
    if not parts:
        return 0, "ФИО не задано"

    surname = parts[0]
    if not _token_hit(profile, surname):
        return 0, "фамилия не совпала"

    name_hit = len(parts) < 2 or _token_hit(profile, parts[1])
    company_hit = _company_hit(profile, company_name, domain)

    if company_hit:
        note = f"профиль называет компанию: {profile.companies[0] if profile.companies else profile.position}"
        return 2, note
    if name_hit:
        return 1, "совпало только ФИО, компания в профиле не названа"
    return 0, "совпала фамилия, имя нет"


def _company_hit(profile: VkProfile, company_name: str, domain: str) -> bool:
    """Упомянута ли компания в местах работы из профиля."""
    probes: list[str] = []
    stem = _probe((domain or "").split(".")[0])
    if len(stem) >= 4:
        probes.append(stem)
    latin = _probe(translit(company_name or ""))
    if len(latin) >= 5:
        probes.append(latin)
    for word in re.split(r"[\s,«»\"'()\-]+", company_name or ""):
        word = _probe(word)
        if len(word) >= 5:
            probes.append(word)
    if not probes:
        return False

    haystack = _probe(" ".join(profile.companies + [profile.position]))
    if not haystack:
        return False
    return any(probe in haystack for probe in probes)


def channel(profile: VkProfile, strength: int, note: str = "") -> Channel:
    """Канал VK из профиля. Ссылка на профиль и есть доказательство."""
    return Channel(
        kind="vk",
        value=profile.url,
        source_kind="vk_api",
        source_url=profile.url,
        is_valid=True,
        guessed=False,
        strength=strength,
        check_note=note or "найден поиском VK по ФИО и компании",
    )


def find_channel(
    full_name: str,
    company_name: str = "",
    domain: str = "",
    city_id: int = 0,
    count: int = 10,
    timeout: int = 15,
) -> tuple[Channel | None, str]:
    """Найти профиль VK конкретного человека.

    Возвращает (канал или None, пояснение). Пояснение всегда заполнено, даже
    при успехе: в карточке должно быть видно, на каком основании профиль признан
    этим человеком.
    """
    ready, why = available()
    if not ready:
        return None, why

    try:
        found = search_people(query=full_name, city_id=city_id, count=count, timeout=timeout)
    except VkError as exc:
        return None, str(exc)

    best: tuple[int, VkProfile, str] | None = None
    for profile in found:
        strength, note = match_person(profile, full_name, company_name, domain)
        if strength > (best[0] if best else 0):
            best = (strength, profile, note)

    if best is None or best[0] == 0:
        return None, f"в VK не нашлось профиля под это ФИО (просмотрено {len(found)})"
    strength, profile, note = best
    return channel(profile, strength, note), note


def discover(
    company_name: str,
    position: str = "",
    city_id: int = 0,
    count: int = 20,
    timeout: int = 15,
) -> tuple[list[VkProfile], str]:
    """Найти людей в компании по названию, без фамилии.

    Это то, чего не умеет ни один другой источник в системе: спросить «кто
    работает в этой компании на такой должности». Возвращает профили и
    пояснение, почему их нет, если нет.
    """
    ready, why = available()
    if not ready:
        return [], why

    try:
        found = search_people(
            company=company_name, position=position, city_id=city_id, count=count, timeout=timeout
        )
    except VkError as exc:
        return [], str(exc)

    # VK не всегда соблюдает фильтр компании, поэтому проверяем сами.
    matched = [
        profile for profile in found
        if _company_hit(profile, company_name, "")
    ]
    if not matched:
        return [], (
            f"VK вернул {len(found)} профилей, ни в одном компания не названа"
            if found else "VK не вернул ни одного профиля по этой компании"
        )
    return matched, f"профилей с этой компанией: {len(matched)} из {len(found)}"
