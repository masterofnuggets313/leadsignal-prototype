"""Проверки петли подтверждения.

Смысл петли в том, что решение человека переживает прогон. Поэтому здесь
проверяется не интерфейс, а два правила, от которых зависит доверие к цифре
precision:

  «не тот» — канал исчезает. Если он вернётся в следующем прогоне, человеку
             придётся разбирать того же тёзку второй раз, и он перестанет
             размечать.
  «тот»    — канал становится подтверждённым (сила 2) и это видно в примечании.
             Иначе ручное подтверждение ничем не отличается от догадки.

Отдельно фиксируется ключ: `@Sergey_Shulyak` и `sergey_shulyak` — один
аккаунт, иначе решение не находится при смене написания.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from leadgen import verdicts  # noqa: E402
from leadgen.models import Channel  # noqa: E402


def ch(kind: str, value: str, strength: int = 1, note: str = "", valid: bool = False) -> Channel:
    return Channel(
        kind=kind,
        value=value,
        source_kind="test",
        source_url="https://example.test",
        is_valid=valid,
        check_note=note,
        strength=strength,
    )


def main() -> int:
    checks: list[tuple[str, bool]] = []

    print("[ключ решения]")
    checks.append((
        "регистр и @ не важны",
        verdicts.key("Telegram", "@Sergey_Shulyak") == verdicts.key("telegram", "sergey_shulyak"),
    ))
    checks.append((
        "пробелы обрезаются",
        verdicts.key(" telegram ", "  @x ") == ("telegram", "x"),
    ))
    checks.append((
        "почта и телеграм с одним значением — разные каналы",
        verdicts.key("email", "x") != verdicts.key("telegram", "x"),
    ))
    checks.append(("пустые значения не падают", verdicts.key(None, None) == ("", "")))

    print("\n[пустой набор решений]")
    channels = [ch("telegram", "@a"), ch("email", "b@c.ru")]
    same = verdicts.apply_to_channels(channels, {})
    checks.append(("каналы сохраняются", len(same) == 2))
    checks.append(("возвращается копия, а не тот же список", same is not channels))

    print("\n[«не тот»]")
    channels = [ch("telegram", "@Sergey_Shulyak"), ch("email", "s@company.ru")]
    decisions = {verdicts.key("telegram", "@sergey_shulyak"): verdicts.VERDICT_NO}
    left = verdicts.apply_to_channels(channels, decisions)
    checks.append(("канал выброшен", len(left) == 1))
    checks.append(("остался именно email", left[0].kind == "email"))
    checks.append((
        "решение нашлось несмотря на регистр",
        all(c.kind != "telegram" for c in left),
    ))

    print("\n[«не тот» не задевает другой тип]")
    channels = [ch("telegram", "@dup"), ch("email", "dup")]
    decisions = {verdicts.key("email", "dup"): verdicts.VERDICT_NO}
    left = verdicts.apply_to_channels(channels, decisions)
    checks.append(("телеграм с тем же значением остался", len(left) == 1 and left[0].kind == "telegram"))

    print("\n[«тот»]")
    weak = ch("telegram", "@real", strength=1, note="совпало ФИО", valid=False)
    decisions = {verdicts.key("telegram", "@real"): verdicts.VERDICT_YES}
    promoted = verdicts.apply_to_channels([weak], decisions)
    checks.append(("канал остался", len(promoted) == 1))
    checks.append(("сила поднята до 2", promoted[0].strength == 2))
    checks.append(("канал признан валидным", promoted[0].is_valid is True))
    checks.append(("примечание начинается с отметки", promoted[0].check_note.startswith(verdicts.MANUAL_NOTE)))
    checks.append(("старое примечание сохранено", "совпало ФИО" in promoted[0].check_note))

    print("\n[«тот» на канале без примечания]")
    bare = ch("telegram", "@bare", strength=0, note="")
    promoted = verdicts.apply_to_channels([bare], {verdicts.key("telegram", "@bare"): verdicts.VERDICT_YES})
    checks.append(("примечание — только отметка", promoted[0].check_note == verdicts.MANUAL_NOTE))
    checks.append(("сила 0 → 2", promoted[0].strength == 2))

    print("\n[«тот» не понижает сильный канал]")
    strong = ch("telegram", "@strong", strength=2, note="проверено userbot")
    promoted = verdicts.apply_to_channels([strong], {verdicts.key("telegram", "@strong"): verdicts.VERDICT_YES})
    checks.append(("сила осталась 2", promoted[0].strength == 2))
    checks.append(("примечание не задублировано", promoted[0].check_note.count(verdicts.MANUAL_NOTE) == 1))

    print("\n[неразмеченные каналы не трогаются]")
    untouched = ch("email", "keep@company.ru", strength=1, note="MX есть", valid=True)
    out = verdicts.apply_to_channels([untouched], {verdicts.key("telegram", "@other"): verdicts.VERDICT_YES})
    checks.append(("сила та же", out[0].strength == 1))
    checks.append(("примечание то же", out[0].check_note == "MX есть"))
    checks.append(("валидность та же", out[0].is_valid is True))

    print("\n[счётчик размеченного]")
    channels = [
        ch("telegram", "@one"),
        ch("telegram", "@two"),
        ch("email", "three@company.ru"),
    ]
    decisions = {
        verdicts.key("telegram", "@one"): verdicts.VERDICT_YES,
        verdicts.key("telegram", "@two"): verdicts.VERDICT_NO,
    }
    checks.append(("посчитаны оба решения", verdicts.count_marked(channels, decisions) == 2))
    checks.append(("без решений — ноль", verdicts.count_marked(channels, {}) == 0))
    checks.append(("постороннее решение не считается", verdicts.count_marked(channels, {verdicts.key("vk", "x"): "yes"}) == 0))

    failed = [name for name, ok in checks if not ok]
    for name, ok in checks:
        print(f"  {'ok' if ok else 'ФЕЙЛ'}  {name}")

    print()
    if failed:
        print(f"провалено {len(failed)} из {len(checks)}")
        return 1
    print(f"все проверки пройдены ({len(checks)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
