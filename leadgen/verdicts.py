"""Ручные решения по каналам: «это тот человек» или «не тот».

Зачем это нужно. Автоматика ошибается предсказуемо: по ФИО в Telegram
приходит тёзка, а по номеру с сайта — менеджер, а не директор. Проверить это
может только человек, открыв профиль. Если решение нигде не сохранить, тот же
тёзка всплывёт в следующем прогоне, и работу придётся делать заново.

Правило простое и намеренно грубое:

  «не тот»  — канал выбрасывается совсем. Показать его снова значит
              предложить человеку повторно сделать ту же работу.
  «тот»     — канал поднимается до силы 2 и помечается как подтверждённый
              вручную. Дальше он идёт в отбор наравне с проверенными.

Ключ — пара (тип, значение), а не id канала: прогоны разные, каналы
пересоздаются, а `@Sergey_Shulyak` остаётся тем же аккаунтом.
"""
from __future__ import annotations

from .models import Channel, Resolution
from .resolve import score_person, verdict_for

VERDICT_YES = "yes"
VERDICT_NO = "no"

MANUAL_NOTE = "подтверждено вручную"


def key(kind: str, value: str) -> tuple[str, str]:
    """Ключ решения. Значение приводится к нижнему регистру: `@Sergey_Shulyak`
    и `sergey_shulyak` — один аккаунт."""
    return ((kind or "").strip().lower(), (value or "").strip().lstrip("@").lower())


def apply_to_channels(channels: list[Channel], verdicts: dict[tuple[str, str], str]) -> list[Channel]:
    """Применить решения к списку каналов. Возвращает новый список."""
    if not verdicts:
        return list(channels)

    out: list[Channel] = []
    for channel in channels:
        decision = verdicts.get(key(channel.kind, channel.value))
        if decision == VERDICT_NO:
            continue
        if decision == VERDICT_YES:
            channel.strength = max(int(channel.strength or 0), 2)
            channel.is_valid = True
            # Подтвержденный человеком адрес больше не гипотеза по шаблону:
            # иначе он оставался в счетчике «канал-гипотеза» и не поднимал
            # температуру, хотя решение уже принято.
            channel.guessed = False
            channel.check_note = (
                f"{MANUAL_NOTE}; {channel.check_note}" if channel.check_note else MANUAL_NOTE
            )
        out.append(channel)
    return out


def count_marked(channels: list[Channel], verdicts: dict[tuple[str, str], str]) -> int:
    """Сколько каналов в списке уже имеют решение — для счётчика в интерфейсе."""
    return sum(1 for ch in channels if key(ch.kind, ch.value) in verdicts)


def apply_to_resolution(
    resolution: Resolution,
    verdicts: dict[tuple[str, str], str],
    cfg: dict,
) -> None:
    """Применить решения человека к результату пайплайна — целиком.

    Живёт здесь, а не в runner.py, потому что это не «ещё один вызов», а
    четыре связанных шага, и забыть любой из них легко:

      1. выкинуть «не тот» из каналов человека;
      2. переложить результат обратно в `person.channels` — в базу каналы
         пишутся оттуда, и без этого шага «не тот» остаётся в карточке;
      3. пересчитать score — иначе снятый канал продолжает держать 0.84;
      4. объяснить в карточке, почему каналов стало меньше.

    Один раз шаг 2 был пропущен, и петля работала только на бумаге:
    канал исчезал из ответа функции и оставался в интерфейсе.
    """
    if not verdicts:
        return

    if resolution.person is not None:
        before = len(resolution.channels)
        resolution.channels = apply_to_channels(resolution.channels, verdicts)
        resolution.person.channels = resolution.channels
        resolution.score, resolution.sources_agree, resolution.reasons = score_person(
            resolution.person, cfg
        )
        resolution.verdict = verdict_for(resolution.score, cfg)

        dropped = before - len(resolution.channels)
        if dropped > 0:
            # Без этой строки карточка противоречит себе: «источников: 2»,
            # а каналов нет. Причина — ручное решение, её надо назвать.
            resolution.reasons.append(f"снято вручную каналов: {dropped}")

    resolution.company_channels = apply_to_channels(resolution.company_channels, verdicts)
