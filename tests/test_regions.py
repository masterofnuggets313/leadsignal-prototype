#!/usr/bin/env python3
"""Регион и город из адреса извещения.

Проверка на живых строках, которые встречаются в ЕИС: 223-ФЗ пишет адрес
полностью, печатная форма 44-ФЗ сокращениями и без запятых. Именно на
сокращениях фильтр по городу и ломался.
"""
from __future__ import annotations

import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from leadgen.regions import city_of, region_from_inn, region_of, resolve_region  # noqa: E402

CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, detail: object = "") -> None:
    CHECKS.append((name, bool(condition), str(detail)))


# 223-ФЗ: полная запись, город через «Г..».
dagestan = "367018, РЕСПУБЛИКА ДАГЕСТАН, Г.. МАХАЧКАЛА, ПР-КТ НАСУРТДИНОВА, Д. 1"
check("республика из адреса", region_of(dagestan) == "Республика Дагестан", region_of(dagestan))
check("город из адреса", city_of(dagestan) == "Махачкала", city_of(dagestan))

moscow = "119002, Г.МОСКВА, вн.тер.г. МУНИЦИПАЛЬНЫЙ ОКРУГ АРБАТ, УЛ. АРБАТ, Д. 10"
check("Москва без слова область", region_of(moscow) == "Москва", region_of(moscow))
check("город Москва", city_of(moscow) == "Москва", city_of(moscow))

spb = "191015, Г.САНКТ-ПЕТЕРБУРГ, УЛ. КАВАЛЕРГАРДСКАЯ, Д.42"
check("Санкт-Петербург", region_of(spb) == "Санкт-Петербург", region_of(spb))

novgorod = "173007, НОВГОРОДСКАЯ ОБЛАСТЬ, Г.. ВЕЛИКИЙ НОВГОРОД, ТЕР. КРЕМЛЬ, СТР. 8"
check("область строчными", region_of(novgorod) == "Новгородская область", region_of(novgorod))
check("город из двух слов", city_of(novgorod) == "Великий Новгород", city_of(novgorod))

krai = "353185, КРАСНОДАРСКИЙ КРАЙ, Р-Н КОРЕНОВСКИЙ, Г.. КОРЕНОВСК, УЛ. ОКТЯБРЬСКАЯ, Д. 1"
check("край", region_of(krai) == "Краснодарский край", region_of(krai))

saha = "678070, РЕСПУБЛИКА САХА (ЯКУТИЯ), У. МЕГИНО-КАНГАЛАССКИЙ, С. МАЙЯ, Д. 21"
check("республика со скобкой", region_of(saha) == "Республика Саха (Якутия)", region_of(saha))

okrug = "628000, ХАНТЫ-МАНСИЙСКИЙ АВТОНОМНЫЙ ОКРУГ - ЮГРА, Г. ХАНТЫ-МАНСИЙСК, УЛ. МИРА"
check(
    "автономный округ без второго имени",
    region_of(okrug) == "Ханты-Мансийский автономный округ",
    region_of(okrug),
)
check("город в округе", city_of(okrug) == "Ханты-Мансийск", city_of(okrug))

# 44-ФЗ: сокращения и обратный порядок «город, затем г».
yaroslavl = "Российская Федерация, 150049, Ярославская обл, Ярославль г, Свободы ул, 42"
check("обл раскрывается", region_of(yaroslavl) == "Ярославская область", region_of(yaroslavl))
check("город после названия", city_of(yaroslavl) == "Ярославль", city_of(yaroslavl))

ossetia = "Российская Федерация, 362015, Северная Осетия - Алания Респ, Владикавказ г"
check(
    "респ в конце даёт республику впереди",
    region_of(ossetia) == "Республика Северная Осетия - Алания",
    region_of(ossetia),
)

udmurtia = "Российская Федерация, 427820, Удмуртская Респ, Малопургинский р-н, Малая Пурга с."
check(
    "прилагательное плюс респ",
    region_of(udmurtia) == "Удмуртская Республика",
    region_of(udmurtia),
)

tatarstan = "422110, Респ Татарстан (Татарстан), р-н Кукморский, пгт Кукмор"
check("повтор в скобках убирается", region_of(tatarstan) == "Республика Татарстан", region_of(tatarstan))

nn = "603011, г.Н.Новгород ул.Чонгарская, д.13"
check("город без запятой перед улицей", city_of(nn) == "Нижний Новгород", city_of(nn))
check("регион по сокращению города", region_of(nn) == "Нижегородская область", region_of(nn))

perm = "614000, ПЕРМСКИЙ КРАЙ, г.о. ПЕРМСКИЙ, Г.. ПЕРМЬ, УЛ. ПЕТРОПАВЛОВСКАЯ, Д. 53"
check("городской округ не город", city_of(perm) == "Пермь", city_of(perm))

check("пустой адрес", region_of("") == "" and city_of("") == "", (region_of(""), city_of("")))
check("дом не становится городом", city_of("367018, РЕСПУБЛИКА ДАГЕСТАН, Д. 1") == "", city_of("367018, РЕСПУБЛИКА ДАГЕСТАН, Д. 1"))

# ИНН: запасной путь, когда адрес пустой или обрезанный.
check("ИНН Дагестана", region_from_inn("0572004299") == "Республика Дагестан", region_from_inn("0572004299"))
check("ИНН Москвы", region_from_inn("7707083893") == "Москва", region_from_inn("7707083893"))
check("короткий ИНН не угадывается", region_from_inn("7707") == "", region_from_inn("7707"))
check("мусор вместо ИНН", region_from_inn("нет") == "", region_from_inn("нет"))
check(
    "адрес важнее ИНН",
    resolve_region("191015, Г.САНКТ-ПЕТЕРБУРГ, УЛ. КАВАЛЕРГАРДСКАЯ", "7707083893") == "Санкт-Петербург",
    resolve_region("191015, Г.САНКТ-ПЕТЕРБУРГ", "7707083893"),
)
check(
    "без адреса работает ИНН",
    resolve_region("", "7707083893") == "Москва",
    resolve_region("", "7707083893"),
)

failed = [name for name, ok, _ in CHECKS if not ok]
for name, ok, detail in CHECKS:
    print(f"  {'ok' if ok else 'ФЕЙЛ'}  {name}" + ("" if ok else f"  -> {detail}"))

print()
if failed:
    print(f"провалено {len(failed)} из {len(CHECKS)}")
    raise SystemExit(1)
print(f"все проверки пройдены ({len(CHECKS)})")
