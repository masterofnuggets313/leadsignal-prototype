"""Модели данных прототипа. Ничего лишнего: только то, что нужно для замера гипотезы."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Optional

from . import phones

# email | telegram | github | vk | habr | linkedin | tenchat | x | ok | dzen
# Строкой, а не Literal: список сетей расширяется, и это не должно ломать типы.
ChannelKind = str
Verdict = Literal["yes", "no", "unknown"]
RoleClass = Literal["decision_maker", "influencer", "unknown"]

# Порядок предпочтения канала: сначала то, что реально читают и на что отвечают.
CHANNEL_ORDER = {
    "telegram": 0,
    "phone": 1,
    "email": 2,
    "whatsapp": 3,
    "max": 4,
    "github": 4,
    "vk": 5,
    "habr": 6,
    "tenchat": 7,
    "linkedin": 8,
    "x": 9,
    "ok": 10,
    "dzen": 11,
}

CHANNEL_LABELS = {
    "telegram": "Telegram",
    "phone": "Телефон",
    "email": "Email",
    "whatsapp": "WhatsApp",
    "max": "MAX",
    "github": "GitHub",
    "vk": "ВКонтакте",
    "habr": "Хабр",
    "tenchat": "TenChat",
    "linkedin": "LinkedIn",
    "x": "X",
    "ok": "Одноклассники",
    "dzen": "Дзен",
}


@dataclass
class Evidence:
    """Ссылка-доказательство. Контакт без evidence не считается найденным."""

    source_kind: str
    url: str
    quote: str = ""

    def as_dict(self) -> dict:
        return {"source_kind": self.source_kind, "url": self.url, "quote": self.quote}


@dataclass
class Company:
    name: str
    site: str = ""
    inn: str = ""
    segment: str = ""
    city: str = ""


@dataclass
class Person:
    full_name: str
    role: str = ""
    role_class: RoleClass = "unknown"
    company: str = ""
    evidence: list[Evidence] = field(default_factory=list)
    channels: list["Channel"] = field(default_factory=list)

    def source_kinds(self) -> set[str]:
        return {e.source_kind for e in self.evidence}


@dataclass
class Channel:
    kind: ChannelKind
    value: str
    source_kind: str
    source_url: str
    # Чем найден: номер телефона, ФИО, адрес и т.п. Показывается в карточке
    # рядом с каналом — человек должен видеть, откуда взялась информация.
    source_value: str = ""
    is_valid: bool = False
    check_note: str = ""
    guessed: bool = False
    strength: int = 0
    # Даты — не украшение. Без них «свежесть» в отчёте считалась по дате
    # прогона, а не по дате контакта, и всегда выходило 100%.
    found_at: str = ""
    last_checked_at: str = ""

    def as_dict(self) -> dict:
        return {
            "kind": self.kind,
            "value": self.value,
            "source_kind": self.source_kind,
            "source_url": self.source_url,
            "source_value": self.source_value,
            "is_valid": self.is_valid,
            "check_note": self.check_note,
            "guessed": self.guessed,
            "strength": self.strength,
            "found_at": self.found_at,
            "last_checked_at": self.last_checked_at,
        }


@dataclass
class Resolution:
    company: Company
    person: Optional[Person]
    channels: list[Channel]
    score: float
    verdict: Verdict
    reasons: list[str] = field(default_factory=list)
    sources_agree: int = 0
    # Каналы уровня компании (подвал сайта, страница контактов). Это не ЛПР,
    # но реальная точка входа для аутрича, когда личный хендл не найден.
    company_channels: list[Channel] = field(default_factory=list)

    @property
    def best_company_channel(self) -> Optional[Channel]:
        valid = [c for c in self.company_channels if c.is_valid]
        if not valid:
            return None
        return sorted(valid, key=lambda c: CHANNEL_ORDER.get(c.kind, 99))[0]

    @property
    def best_channel(self) -> Optional[Channel]:
        valid = [c for c in self.channels if c.is_valid]
        if not valid:
            return None
        return sorted(valid, key=lambda c: CHANNEL_ORDER.get(c.kind, 99))[0]

    # ------------------------------------------------------------------
    # Телефон
    # ------------------------------------------------------------------
    #
    # Телефон здесь не «еще один канал», а обязательное поле карточки.
    # Без номера лид не продается: письмо можно не открыть, в мессенджер не
    # ответить, а звонок требует номера. Поэтому у телефона две ступени и
    # всегда видно, какая из них сработала:
    #
    #   личный   — номер стоит в блоке сотрудника или пришел от провайдера;
    #   компании — номер опубликован компанией: подвал, шапка, контакты.
    #
    # Второй ступенью нельзя закрывать первую молча: позвонив на общий номер,
    # продавец попадет в reception, и это нормально, если он знает заранее.

    def _phones(self, channels: list[Channel]) -> list[Channel]:
        found = [
            c for c in channels
            if c.kind == "phone" and not c.guessed and (c.is_valid or c.strength >= 1)
        ]
        # Сильный номер первым, при равенстве — тот, что короче в записи:
        # так в карточку попадает нормальный номер, а не строка с добавочным.
        return sorted(found, key=lambda c: (-c.strength, len(c.value)))

    @property
    def person_phone(self) -> Optional[Channel]:
        phones = self._phones(self.channels)
        return phones[0] if phones else None

    @property
    def company_phone(self) -> Optional[Channel]:
        phones = self._phones(self.company_channels)
        return phones[0] if phones else None

    @property
    def best_phone(self) -> Optional[Channel]:
        """Лучший доступный номер: личный, иначе компании."""
        return self.person_phone or self.company_phone

    @property
    def phone(self) -> str:
        channel = self.best_phone
        return channel.value if channel else ""

    @property
    def phone_owner(self) -> str:
        """Чей номер. Пустая строка означает, что телефона нет вообще.

        Правило живёт в `phones.owner`, а не здесь: городской номер рядом с ФИО
        это рабочий номер отдела, а не личный канал человека. Раньше здесь
        возвращалось «личный» на любой номер человека, и в выгрузку уходило
        «личный» у приёмной.
        """
        channel = self.best_phone
        if channel is None:
            return ""
        level = "person" if channel is self.person_phone else "company"
        return phones.owner(channel.value, level)

    @property
    def phone_ready(self) -> bool:
        return bool(self.phone)

    @property
    def phone_note(self) -> str:
        channel = self.best_phone
        if channel is None:
            return "телефона нет ни у человека, ни у компании"
        owner = self.phone_owner
        source = channel.check_note or channel.source_url
        return f"номер {owner}: {source}" if source else f"номер {owner}"

    def as_row(self) -> dict:
        best = self.best_channel
        return {
            "company": self.company.name,
            "inn": self.company.inn,
            "site": self.company.site,
            "person": self.person.full_name if self.person else "",
            "role": self.person.role if self.person else "",
            "role_class": self.person.role_class if self.person else "",
            "score": round(self.score, 3),
            "verdict": self.verdict,
            "sources_agree": self.sources_agree,
            "best_channel_kind": best.kind if best else "",
            "best_channel": best.value if best else "",
            "phone": self.phone,
            "phone_owner": self.phone_owner,
            "company_channel": "; ".join(
                f"{c.kind}:{c.value}" for c in self.company_channels
            ),
            "channels_found": "; ".join(f"{c.kind}:{c.value}" for c in self.channels),
            "evidence": " | ".join(
                f"{e.source_kind}:{e.url}" for e in (self.person.evidence if self.person else [])
            ),
            "reasons": "; ".join(self.reasons),
        }
