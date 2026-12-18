"""Адаптер финансовых данных компании: выручка, прибыль, динамика по годам.

Принцип: без реального источника данных не показываем ничего. В现阶段
провайдер не подключён, поэтому `fetch()` возвращает пустой список — вкладка
«Финансы» в карточке честно покажет «нет данных, нужен провайдер».

Подключение: спроектировано как независимый адаптер. Заполнение таблицы
`company_finances` делает провайдер (DaData «Расширенный», Контур.Фокус
или выгрузка из ЕГРЮЛ/бухгалтерской отчётности), бизнес-логика не меняется.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)


def available(cfg: dict | None) -> tuple[bool, str]:
    conf = (cfg or {}).get("finance") or {}
    if not conf.get("enabled"):
        return False, "провайдер финансов не подключён"
    if not conf.get("provider"):
        return False, "не выбран провайдер финансов"
    return True, ""


def fetch(inn: str, cfg: dict | None = None) -> list[dict]:
    """Вернуть [{year, revenue, profit, source, url, note}] или [].

    Пока ни одного реального провайдера нет — честно пусто.
    """
    ok, why = available(cfg)
    if not ok:
        log.info("финансы не запрошены: %s", why)
        return []
    # Интеграция подключается здесь: один адаптер на провайдера.
    provider = ((cfg or {}).get("finance") or {}).get("provider")
    log.info("провайдер финансов %r ещё не реализован", provider)
    return []
