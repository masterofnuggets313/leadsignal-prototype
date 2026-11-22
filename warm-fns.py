"""Прогрев кэша ФНС по нишам и регионам.

Зачем. Прозрачный бизнес включает капчу по IP после серии запросов, и тогда
прогон откатывается на реестр МСП, который не умеет фильтровать по региону.
Прогрев заранее кладет ответы в `data/cache/fns/`, и на демонстрации прогон
идет из кэша: быстро, без сети и без риска упереться в капчу.

Запуск:
    C:/Python313/python warm-fns.py
    C:/Python313/python warm-fns.py клининг строительство --region 66

Повторный запуск безопасен: свежий кэш не перезапрашивается.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from leadgen import fns, rmsp  # noqa: E402
from leadgen.regions import code_of  # noqa: E402

# Что греть по умолчанию: ниши, которые вероятнее всего спросят на встрече.
DEFAULT_NICHES = ("клининг", "строительство", "логистика", "ит", "производство")
DEFAULT_REGIONS = ("Свердловская область", "Москва", "Челябинская область")


def main(argv: list[str]) -> int:
    niches = [a for a in argv if not a.startswith("--")] or list(DEFAULT_NICHES)
    regions = list(DEFAULT_REGIONS)
    if "--region" in argv:
        index = argv.index("--region")
        if index + 1 < len(argv):
            regions = [argv[index + 1]]
            niches = [n for n in niches if n != argv[index + 1]]

    print(f"ниши: {', '.join(niches)}")
    print(f"субъекты: {', '.join(regions)}")
    print()

    total = 0
    for region in regions:
        code = code_of(region)
        if not code:
            print(f"{region}: код субъекта не разобран, пропуск")
            continue
        for niche in niches:
            okveds = rmsp.okved_for(niche)
            result = fns.search_all(
                region_code=code,
                okveds=okveds,
                query="" if okveds else niche,
                limit=fns.PAGE_SIZE,
                pages=1,
            )
            if result.notes and not result.companies:
                print(f"{region} / {niche}: {result.notes[0]}")
                if any("капчу" in note for note in result.notes):
                    print()
                    print("Капча по IP. Подождите 30 или 60 минут и повторите.")
                    return 1
                continue
            source = "из кэша" if result.from_cache else "собрано"
            print(
                f"{region} / {niche}: {len(result.companies)} компаний "
                f"(всего по ОКВЭД {result.total}), {source}"
            )
            total += len(result.companies)

    print()
    print(f"итого в кэше по этим условиям: {total} компаний")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
