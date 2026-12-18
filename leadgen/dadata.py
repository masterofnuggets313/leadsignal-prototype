"""DaData как источник ЕГРЮЛ-данных: юрлицо, ИНН, руководитель.

Заменяет Контур.Фокус на прототипе: DaData отдаёт те же сведения из ЕГРЮЛ,
включая ФИО и должность руководителя.

Главная ловушка: поиск по названию неоднозначен. По запросу «Hoff» находятся
четыре разных «ООО ХОФФ» в разных регионах. Поэтому основной путь — ИНН,
а поиск по названию работает только как запасной и всегда помечается
как неподтверждённый: написать не тому директору хуже, чем не написать никому.
"""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import requests

log = logging.getLogger(__name__)

BASE = "https://suggestions.dadata.ru/suggestions/api/4_1/rs"
TIMEOUT = 20
CONFIG_PATH = Path(__file__).resolve().parent.parent / "dadata.local.json"

# ИНН юрлица — 10 цифр, ИП — 12. Длинный вариант идёт первым: иначе
# альтернатива съест первые 10 цифр и обрежет номер. (?![0-9]) не даёт
# прихватить часть более длинного числа.
_INN_RE = re.compile(r"ИНН[\s:№]*([0-9]{12}|[0-9]{10})(?![0-9])", re.IGNORECASE)
_OGRN_RE = re.compile(r"ОГРН[ИП]*[\s:№]*([0-9]{15}|[0-9]{13})(?![0-9])", re.IGNORECASE)


@dataclass
class Party:
    """Юрлицо из ЕГРЮЛ в объёме, который нужен лидогену."""

    inn: str = ""
    ogrn: str = ""
    kpp: str = ""
    name: str = ""
    short_name: str = ""
    status: str = ""
    okved: str = ""
    okved_type: str = ""
    city: str = ""
    address: str = ""
    director_name: str = ""
    director_post: str = ""
    employee_count: int | None = None
    branch_count: int | None = None
    confirmed_by_inn: bool = False
    raw_management: dict = field(default_factory=dict)

    @property
    def is_active(self) -> bool:
        return self.status == "ACTIVE"

    @property
    def director_person(self) -> str:
        """ФИО руководителя или пусто, если управляет юрлицо."""
        return clean_person_name(self.director_name)

    @property
    def is_director_role(self) -> bool:
        post = (self.director_post or "").lower()
        return any(
            word in post
            for word in ("директор", "руководител", "президент", "управляющ", "генеральн")
        )


_ORG_MARKERS = (
    "ооо", "оао", "зао", "пао", "ао ", "нко", "фонд", "общество",
    "предприятие", "компания", "корпорация", "управляющая", "ответственностью",
    "товарищество", "кооператив", "учреждение", "организация",
)
_IP_PREFIX = re.compile(r"^(ип|индивидуальный предприниматель)\s+", re.IGNORECASE)


def clean_person_name(raw: str) -> str:
    """Приводит поле руководителя к ФИО или к пустой строке.

    DaData кладёт в management.name не только людей: если компанией управляет
    другое юрлицо, там окажется «ООО "НОВОЕ РЕШЕНИЕ"». Без этой проверки
    название организации попадает в карточку как ЛПР.
    """
    name = (raw or "").strip()
    if not name:
        return ""
    low = name.lower()
    if any(marker in low for marker in _ORG_MARKERS):
        return ""
    if re.search(r"\d", name):
        return ""
    return _IP_PREFIX.sub("", name).strip()


def is_managed_by_org(raw: str) -> bool:
    low = (raw or "").lower()
    return bool(low) and any(marker in low for marker in _ORG_MARKERS)


def _credentials() -> tuple[str, str]:
    key = os.environ.get("DADATA_API_KEY", "").strip()
    secret = os.environ.get("DADATA_SECRET", "").strip()
    if key:
        return key, secret
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            return data.get("api_key", "").strip(), data.get("secret", "").strip()
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("dadata: не прочитал %s: %s", CONFIG_PATH, exc)
    return "", ""


def available() -> bool:
    key, _ = _credentials()
    return bool(key)


def _headers() -> dict:
    key, secret = _credentials()
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Authorization": f"Token {key}",
    }
    if secret:
        headers["X-Secret"] = secret
    return headers


def _to_party(item: dict, confirmed: bool) -> Party:
    data = item.get("data") or {}
    state = data.get("state") or {}
    management = data.get("management") or {}
    address = data.get("address") or {}
    name = data.get("name") or {}

    return Party(
        inn=str(data.get("inn") or ""),
        ogrn=str(data.get("ogrn") or ""),
        kpp=str(data.get("kpp") or ""),
        name=item.get("value") or name.get("full_with_opf") or "",
        short_name=name.get("short_with_opf") or "",
        status=str(state.get("status") or ""),
        okved=str(data.get("okved") or ""),
        okved_type=str(data.get("okved_type") or ""),
        city=str(address.get("data", {}).get("city") or address.get("value") or ""),
        address=str(address.get("unrestricted_value") or address.get("value") or ""),
        director_name=str(management.get("name") or ""),
        director_post=str(management.get("post") or ""),
        employee_count=data.get("employee_count"),
        branch_count=data.get("branch_count"),
        confirmed_by_inn=confirmed,
        raw_management=management,
    )


def by_inn(inn: str) -> Party | None:
    """Точный запрос по ИНН. Единственный надёжный способ."""
    inn = re.sub(r"\D", "", inn or "")
    if len(inn) not in (10, 12):
        return None
    if not available():
        log.warning("dadata: ключ не задан")
        return None
    try:
        response = requests.post(
            f"{BASE}/findById/party",
            headers=_headers(),
            json={"query": inn, "branch_type": "MAIN"},
            timeout=TIMEOUT,
        )
    except requests.RequestException as exc:
        log.warning("dadata by_inn %s: %s", inn, exc)
        return None
    if response.status_code != 200:
        log.warning("dadata by_inn %s: HTTP %s", inn, response.status_code)
        return None
    suggestions = response.json().get("suggestions") or []
    if not suggestions:
        return None
    return _to_party(suggestions[0], confirmed=True)


def suggest(query: str, city: str = "", count: int = 5) -> list[Party]:
    """Поиск по названию. Возвращает кандидатов, ни один не подтверждён."""
    query = (query or "").strip()
    if len(query) < 3 or not available():
        return []
    payload: dict = {"query": query, "count": count}
    if city:
        payload["locations"] = [{"city": city}]
        payload["locations_boost"] = [{"city": city}]
    try:
        response = requests.post(
            f"{BASE}/suggest/party",
            headers=_headers(),
            json=payload,
            timeout=TIMEOUT,
        )
    except requests.RequestException as exc:
        log.warning("dadata suggest %s: %s", query, exc)
        return []
    if response.status_code != 200:
        log.warning("dadata suggest %s: HTTP %s", query, response.status_code)
        return []
    return [_to_party(item, confirmed=False) for item in response.json().get("suggestions") or []]


def check_email(email: str, timeout: int = 15) -> tuple[int, str] | None:
    """Проверка адреса через DaData. None — проверить нечем.

    Возвращает (уровень, пояснение) в той же шкале, что и `verify.check_email`:
    2 — адрес признан существующим, 1 — сомнителен, 0 — отвергнут.

    Важно про бесплатный тариф: метод `clean/email` отвечает `qc: 0` даже на
    явно несуществующий домен, то есть не проверяет ничего. Ноль здесь —
    это «не проверяли», а не «адреса нет», и подменять одно другим нельзя:
    иначе все адреса разом стали бы плохими.
    """
    if not available() or not (email or "").strip():
        return None
    try:
        response = requests.post(
            "https://cleaner.dadata.ru/api/v1/clean/email",
            headers=_headers(),
            json=[email.strip()],
            timeout=timeout,
        )
    except requests.RequestException as exc:
        log.warning("dadata check_email %s: %s", email, exc)
        return None
    if response.status_code != 200:
        log.warning("dadata check_email: HTTP %s", response.status_code)
        return None
    try:
        item = (response.json() or [{}])[0]
    except (ValueError, IndexError):
        return None

    qc = item.get("qc")
    if qc == 2:
        return 2, "DaData: адрес подтверждён"
    if qc == 1:
        return 1, "DaData: адрес сомнителен"
    # qc == 0 или поля нет — тариф не проверяет, отдаём «не знаю».
    return None


def extract_inn(text: str) -> str:
    """Достаёт ИНН из текста страницы реквизитов или подвала сайта."""
    if not text:
        return ""
    match = _INN_RE.search(text)
    return match.group(1) if match else ""


def extract_ogrn(text: str) -> str:
    if not text:
        return ""
    match = _OGRN_RE.search(text)
    return match.group(1) if match else ""


def pick_best(candidates: list[Party], company_name: str, city: str = "") -> Party | None:
    """Выбирает кандидата, только если он один и статус активный.

    Если подходящих больше одного — возвращает None: пусть решает человек
    или LLM-арбитр, а не догадка по строковому сходству.
    """
    active = [c for c in candidates if c.is_active]
    if not active:
        return None
    if city:
        local = [c for c in active if city.lower() in (c.city or "").lower()]
        if local:
            active = local
    if len(active) == 1:
        return active[0]
    return None
