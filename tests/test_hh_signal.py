#!/usr/bin/env python3
"""Офлайн-тесты логики сигнала hh. Без сети: HiringSignal собирается руками.

    python -m tests.test_hh_signal
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from leadgen.hh import HiringSignal, rank_key  # noqa: E402

CHECKS: list[tuple[str, bool]] = []


def check(label: str, condition: bool) -> None:
    CHECKS.append((label, bool(condition)))


def make(company: str, vacancies: int, total: int | None) -> HiringSignal:
    return HiringSignal(
        employer_id="1",
        company=company,
        area="Москва",
        vacancies=vacancies,
        total_open=total,
    )


def main() -> int:
    print("[доля триггера]")
    check("16 из 269 — доля считается", abs(make("Hoff", 16, 269).trigger_share - 0.0595) < 1e-3)
    check("нет total_open — доли нет", make("X", 3, None).trigger_share is None)
    check("total_open = 0 — доли нет, без деления на ноль", make("X", 3, 0).trigger_share is None)

    print("\n[сила сигнала]")
    check("3+ триггерных роли → hot", make("A", 3, 500).strength == "hot")
    check("2 роли → warm", make("A", 2, 500).strength == "warm")
    check("1 роль при большом найме → weak", make("A", 1, 500).strength == "weak")
    check("1 роль при найме 1 → micro, а не hot", make("A", 1, 1).strength == "micro")
    check("100% доли при найме 1 не делает hot", make("A", 1, 1).strength != "hot")
    check("гигант → enterprise даже при 5 ролях", make("Ozon", 5, 6138).strength == "enterprise")
    check(
        "не смогли узнать общий найм, но 2+ роли → unverified, не выброс",
        make("A", 2, None).strength == "unverified",
    )
    check("не смогли узнать найм и 1 роль → ?", make("A", 1, None).strength == "?")
    check("unverified не слабее weak", make("A", 2, None).strength != "weak")
    check("кадровое агентство отсекается", make("Кадровый Компас", 3, 10).strength == "agency")
    check("HR Diamond отсекается", make("HR Diamond", 1, 1).strength == "agency")

    print("\n[порядок]")
    hot = make("Hoff", 16, 269)
    warm = make("МИЭЛЬ", 2, 136)
    enterprise = make("Ozon", 5, 6138)
    agency = make("Кадровый Компас", 3, 10)
    ranked = sorted([enterprise, agency, warm, hot], key=rank_key, reverse=True)
    check("hot впереди warm", ranked.index(hot) < ranked.index(warm))
    check("warm впереди enterprise", ranked.index(warm) < ranked.index(enterprise))
    check("агентство последнее", ranked[-1] is agency)

    failed = [label for label, ok in CHECKS if not ok]
    for label, ok in CHECKS:
        print(f"  {'ok  ' if ok else 'FAIL'}  {label}")
    print()
    if failed:
        print(f"провалено: {len(failed)} из {len(CHECKS)}")
        return 1
    print("все проверки пройдены")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
