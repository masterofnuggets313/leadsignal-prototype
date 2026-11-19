"""Модели данных прототипа. Ничего лишнего: только то, что нужно для замера гипотезы."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Optional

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
            "company_channel": "; ".join(
                f"{c.kind}:{c.value}" for c in self.company_channels
            ),
            "channels_found": "; ".join(f"{c.kind}:{c.value}" for c in self.channels),
            "evidence": " | ".join(
                f"{e.source_kind}:{e.url}" for e in (self.person.evidence if self.person else [])
            ),
            "reasons": "; ".join(self.reasons),
        }
