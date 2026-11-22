"""Резолв: слияние кандидатов из разных источников, арбитраж и скоринг."""
from __future__ import annotations

import logging

from .models import Company, Person, Resolution
from .normalize import translit
from . import contact_status

log = logging.getLogger(__name__)

ROLE_MATCH = {"decision_maker": 1.0, "influencer": 0.5, "unknown": 0.15}


def recency_factor(person: Person) -> float | None:
    """Свежесть канала по датам находки и проверки. None — дат нет.

    Раньше здесь стояла константа 0.8, и это было 15% score, выдуманные
    одинаково для всех. Проект построен на честных цифрах, поэтому лучше
    не учитывать свежесть вовсе, чем подставлять среднее.

    Считается по самому свежему каналу: если хотя бы один канал проверен
    недавно, человек актуален. Коэффициент падает от 1.0 до 0.2 по мере
    расхода срока жизни этого канала.
    """
    worst = None
    for channel in person.channels:
        age = contact_status.age_days(channel)
        if age is None:
            continue
        ttl = contact_status.ttl_days(channel) or 180
        ratio = age / ttl if ttl else 1.0
        worst = ratio if worst is None else min(worst, ratio)
    if worst is None:
        return None
    return round(max(0.2, 1.0 - 0.8 * min(1.0, worst)), 3)


def _name_tokens(full_name: str) -> set[str]:
    return {translit(part) for part in full_name.split() if len(part) >= 3}


def same_person(a: Person, b: Person) -> bool:
    """Два токена совпали — считаем одним человеком.

    Грубо, но для прототипа достаточно: «Иванов Иван Иванович» и «Иван Иванов»
    схлопываются, «Иван Петров» и «Иван Сидоров» — нет.
    """
    left, right = _name_tokens(a.full_name), _name_tokens(b.full_name)
    if len(left) < 2 or len(right) < 2:
        return False
    return len(left & right) >= 2


def merge_people(people: list[Person]) -> list[Person]:
    merged: list[Person] = []
    for person in people:
        target = next((m for m in merged if same_person(m, person)), None)
        if target is None:
            merged.append(person)
            continue

        # Роль из ЕГРЮЛ авторитетнее, чем подпись на сайте.
        person_from_egrul = any(e.source_kind == "egrul" for e in person.evidence)
        target_from_egrul = any(e.source_kind == "egrul" for e in target.evidence)
        if person_from_egrul and not target_from_egrul:
            target.full_name = person.full_name
            target.role = person.role
            target.role_class = person.role_class

        for ev in person.evidence:
            if all(e.url != ev.url for e in target.evidence):
                target.evidence.append(ev)
        for channel in person.channels:
            key = (channel.kind, channel.value.lower())
            if all((c.kind, c.value.lower()) != key for c in target.channels):
                target.channels.append(channel)
    return merged


def score_person(person: Person, cfg: dict) -> tuple[float, int, list[str]]:
    weights = cfg["scoring"]["weights"]
    reasons: list[str] = []

    kinds = set(person.source_kinds())
    sources_agree = len(kinds)

    source_agreement = min(1.0, sources_agree / 2.0)
    role_match = ROLE_MATCH.get(person.role_class, 0.15)
    best_strength = max([c.strength for c in person.channels if not c.guessed] or [0])
    channel_validity = min(1.0, best_strength / 2.0)

    # Взвешенное среднее по тем составляющим, которые известны. Если дат нет,
    # вес свежести не подставляется нулем (это занизило бы всех одинаково) и
    # не выдумывается константой: он просто выходит из расчета, а в причинах
    # появляется строка об этом.
    parts: list[tuple[float, float]] = [
        (weights["source_agreement"], source_agreement),
        (weights["role_match"], role_match),
        (weights["channel_validity"], channel_validity),
    ]
    recency = recency_factor(person)
    if recency is None:
        reasons.append("дата публикации неизвестна: свежесть в score не учитывалась")
    else:
        parts.append((weights["recency"], recency))

    total_weight = sum(weight for weight, _ in parts)
    score = sum(weight * value for weight, value in parts) / total_weight if total_weight else 0.0

    min_sources = cfg["scoring"]["min_sources_for_full_score"]
    # Потолок нужен против догадок: один шаблон почты не должен выглядеть как
    # подтвержденный контакт. К официальной публикации он не применяется, иначе
    # извещение закупки, где заказчик сам назвал ФИО, почту и телефон, получает
    # оценку ниже двух догадок. Список таких источников задается в конфиге.
    primary = set(cfg["scoring"].get("primary_sources") or ())
    if sources_agree < min_sources and not (kinds & primary):
        cap = cfg["scoring"]["score_cap_below_min_sources"]
        if score > cap:
            score = cap
            reasons.append(f"score ограничен {cap}: меньше {min_sources} независимых источников")
    elif sources_agree < min_sources and (kinds & primary):
        reasons.append(
            f"источник {', '.join(sorted(kinds & primary))} официальный: "
            "потолок по числу источников не применялся"
        )

    if person.role_class == "decision_maker":
        reasons.append(f"роль «{person.role}» относится к решающим")
    elif person.role_class == "influencer":
        reasons.append(f"роль «{person.role}» — влияние без полномочий")
    else:
        reasons.append("роль не распознана")

    if sources_agree >= 2:
        reasons.append(f"источники: {', '.join(sorted(kinds))}")
    elif sources_agree == 1:
        reasons.append(f"единственный источник: {next(iter(kinds))}")
    else:
        reasons.append("источников нет")

    # Сила канала: 1 это частичное подтверждение, 2 техническое, 3 официальная
    # публикация (извещение ЕИС). Проверки на 1 и 2 оставляли третий случай в
    # ветке «валидного канала нет», и карточка с телефоном и почтой из
    # извещения писала, что канала нет.
    if best_strength >= 3:
        reasons.append("канал из официальной публикации")
    elif best_strength == 2:
        reasons.append("канал подтверждён технически")
    elif best_strength == 1:
        reasons.append("канал подтверждён частично")
    else:
        reasons.append("валидного канала нет")

    return round(score, 3), sources_agree, reasons


def verdict_for(score: float, cfg: dict) -> str:
    accept = cfg["scoring"]["accept_threshold"]
    if score >= accept:
        return "yes"
    if score >= 0.4:
        return "unknown"
    return "no"


def build_resolution(company: Company, people: list[Person], cfg: dict) -> Resolution:
    if not people:
        return Resolution(
            company=company,
            person=None,
            channels=[],
            score=0.0,
            verdict="no",
            reasons=["контакты не найдены ни в одном источнике"],
            sources_agree=0,
        )

    ranked = []
    for person in people:
        score, sources, reasons = score_person(person, cfg)
        from_egrul = any(e.source_kind == "egrul" for e in person.evidence)
        ranked.append((score, from_egrul, sources, reasons, person))
    # При равном score директор из ЕГРЮЛ приоритетнее: это факт из реестра,
    # а не догадка по тексту страницы.
    ranked.sort(
        key=lambda item: (item[0], item[1], item[4].role_class == "decision_maker"),
        reverse=True,
    )

    best_score, _from_egrul, best_sources, reasons, best_person = ranked[0]
    if not any(c.is_valid for c in best_person.channels):
        reasons.append("канал не найден — писать некуда")
    elif not any(c.is_valid and not c.guessed for c in best_person.channels):
        reasons.append(
            "все каналы — гипотезы по паттерну, ни один не найден на странице"
        )

    return Resolution(
        company=company,
        person=best_person,
        channels=best_person.channels,
        score=best_score,
        verdict=verdict_for(best_score, cfg),
        reasons=reasons,
        sources_agree=best_sources,
    )