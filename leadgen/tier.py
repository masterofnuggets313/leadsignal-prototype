"""Температура лида: от горячего к холодному.

Задача — ответить клиенту на один вопрос до того, как он начнёт читать
таблицу: «сюда стоит звонить первым или это пустышка?». Поэтому температура
считается не по количеству найденных полей, а по тому, есть ли канал, по
которому можно связаться именно с этим человеком.

Границы намеренно грубые. Точность здесь вредна: клиенту нужно решение
«горячий / тёплый / холодный», а не 0.73 вместо 0.68.
"""
from __future__ import annotations

TIER_ORDER = {"hot": 0, "warm": 1, "cold": 2, "empty": 3}

TIER_LABELS = {
    "hot": "Горячий",
    "warm": "Тёплый",
    "cold": "Холодный",
    "empty": "Нет данных",
}

TIER_HINTS = {
    "hot": "есть личный канал ЛПР — можно писать или звонить сейчас",
    "warm": "ЛПР найден, но канал только корпоративный — заходить через компанию",
    "cold": "ЛПР найден, контактов нет — нужен новый источник",
    "empty": "ЛПР не найден — компания в базе, но заходить некуда",
}

# Подсказка по телефону. Отдельно от температуры, потому что телефон — это не
# «еще один канал», а условие сделки: без номера лид не готов, чем бы он ни
# был подтвержден. Клиент должен видеть это одной строкой, а не выяснять по
# пустой ячейке в выгрузке.
PHONE_HINTS = {
    "личный": "звонить: номер относится к человеку",
    "компании": "звонить в компанию и просить этого человека по имени",
    "": "телефона нет: сначала добрать номер, иначе лид не готов",
}

# Каналы, которые считаются личной точкой входа. Телефон здесь есть, хотя он
# и не бывает «подтверждён»: номер рядом с ФИО — это уже звонок, а не догадка.
_PERSONAL_KINDS = {"telegram", "phone", "email", "whatsapp"}


def _person_channel_dicts(person: dict) -> list[dict]:
    return [c for c in (person.get("channels") or []) if c.get("kind")]


def classify(people: list[dict], company_channels: list[dict],
             lead_score: float = 0.0) -> dict:
    """Температура + приоритет 0..100 + причины.

    `people` — список людей, у каждого `channels` со статусами
    (verified/probable/unverified/rejected). `company_channels` — каналы
    уровня компании. Статусы уже посчитаны в contact_status.
    """
    people = people or []
    company_channels = company_channels or []

    personal_verified = 0
    personal_usable = 0
    kinds: set[str] = set()
    decision_maker = False

    for person in people:
        if (person.get("role_class") or "") == "decision_maker":
            decision_maker = True
        for channel in _person_channel_dicts(person):
            if channel.get("status") == "rejected":
                continue
            kind = channel.get("kind") or ""
            if kind not in _PERSONAL_KINDS:
                continue
            strong_phone = kind == "phone" and int(channel.get("strength") or 0) >= 2
            if channel.get("guessed") and not strong_phone:
                # Гипотеза по шаблону — не канал связи, а обещание его найти.
                # Считать её поводом для «тёплого» значит продавать воздух.
                continue
            kinds.add(kind)
            personal_usable += 1
            if channel.get("status") == "verified" or strong_phone:
                personal_verified += 1

    company_verified = sum(
        1 for c in company_channels if c.get("status") == "verified"
    )
    for channel in company_channels:
        if channel.get("status") != "rejected":
            kinds.add(channel.get("kind") or "")

    # Чей номер. Личный важнее: звонок сразу человеку, без разговора с
    # reception. Отклонённые и гипотезы не считаются, иначе «номер есть»
    # будет означать «номер, которого нет».
    phone_owner = ""
    for person in people:
        for channel in _person_channel_dicts(person):
            if (
                channel.get("kind") == "phone"
                and channel.get("status") != "rejected"
                and not channel.get("guessed")
            ):
                phone_owner = "личный"
                break
        if phone_owner:
            break
    if not phone_owner:
        for channel in company_channels:
            if channel.get("kind") == "phone" and channel.get("status") != "rejected":
                phone_owner = "компании"
                break

    has_person = bool(people)
    if personal_verified:
        tier = "hot"
    elif personal_usable or company_verified:
        # Компания без ЛПР, но с живой почтой отдела продаж — это «тёплый»:
        # заходить есть куда, просто не к конкретному человеку.
        tier = "warm"
    elif has_person:
        tier = "cold"
    else:
        tier = "empty"

    priority = 0
    reasons: list[str] = []
    if personal_verified:
        priority += 40
        reasons.append(f"личных каналов с подтверждением: {personal_verified}")
    if personal_usable:
        priority += 20
        reasons.append(f"личных каналов всего: {personal_usable}")
    if company_verified:
        priority += 15
        reasons.append(f"корпоративных каналов подтверждено: {company_verified}")
    # Телефон — не украшение списка каналов, а условие звонка. Поэтому он
    # поднимает приоритет выше, чем любая почта, и отдельной строкой.
    if phone_owner == "личный":
        priority += 20
        reasons.append("есть личный номер: можно звонить человеку")
    elif phone_owner == "компании":
        priority += 15
        reasons.append("есть номер компании: вход через reception")
    if decision_maker:
        priority += 10
        reasons.append("есть ЛПР")
    distinct = len({k for k in kinds if k})
    if distinct >= 2:
        priority += 10
        reasons.append(f"типов каналов: {distinct}")
    if lead_score:
        priority += int(round(5 * max(0.0, min(1.0, float(lead_score)))))
    priority = max(0, min(100, priority))

    # Подсказка обязана совпадать с тем, что в counters. «Тёплой» компания
    # становится и от корпоративного канала, когда людей не нашли вовсе, и
    # тогда «ЛПР найден» в подсказке — обещание, которого нет.
    hint = TIER_HINTS[tier]
    if tier == "warm" and not has_person:
        hint = "контакт компании есть, ЛПР не найден — заходить через reception"

    return {
        "tier": tier,
        "tier_label": TIER_LABELS[tier],
        "tier_hint": hint,
        "tier_order": TIER_ORDER[tier],
        "priority": priority,
        "priority_reasons": reasons,
        "phone_owner": phone_owner,
        "phone_ready": bool(phone_owner),
        "phone_hint": PHONE_HINTS[phone_owner],
        "counters": {
            "people": len(people),
            "personal_channels": personal_usable,
            "personal_verified": personal_verified,
            "company_channels_verified": company_verified,
            "channel_kinds": distinct,
            "has_phone": bool(phone_owner),
            # Какие именно типы есть — по этому списку работает фильтр
            # «только телефоны» / «только мессенджеры».
            "kinds": sorted(k for k in kinds if k),
        },
    }


def sort_key(item: dict) -> tuple[int, int]:
    """Сортировка выдачи: сначала горячие, внутри — по приоритету."""
    return (int(item.get("tier_order", 9)), -int(item.get("priority", 0)))
