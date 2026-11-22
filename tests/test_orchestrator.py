"""Проверки плана поиска: что доступно, что выбрано, почему отказ.

Смысл в одном: план должен говорить правду о доступности источников. До этого
слоя выбранные «Закупки ЕИС» без файла извещений и выбранная «База» на пустой
базе давали одинаковый результат — прогон падал внутри ветки, а человек видел
общую ошибку и не понимал, чего не хватает.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "webapp"))

from leadgen.orchestrator import (  # noqa: E402
    Plan,
    Step,
    available_sources,
    build_plan,
)

checks = 0


def ok(label: str) -> None:
    global checks
    checks += 1
    print(f"  ok  {label}")


def eq(got, want, label: str) -> None:
    if got != want:
        raise AssertionError(f"{label}: получено {got!r}, ожидалось {want!r}")
    ok(label)


def truthy(value, label: str) -> None:
    if not value:
        raise AssertionError(f"{label}: пусто")
    ok(label)


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="orch-"))

    # Готовим файлы: извещения с одной записью и список компаний с одной.
    data = work / "data"
    data.mkdir(parents=True)
    (data / "tenders.json").write_text("[]", encoding="utf-8")
    (data / "companies.csv").write_text("name,site\nРомашка,romashka.ru\n", encoding="utf-8")

    cfg = {"sources": {"signals": "hh", "tenders_file": "data/tenders.json",
                       "company_list": "data/companies.csv"}}

    # 1. Пустой файл извещений не считается готовым источником.
    ready = available_sources(cfg, base=work, base_ready=False, base_count=0)
    eq(ready["tenders"]["ready"], False, "пустой файл извещений не готов")
    truthy(ready["tenders"]["why"], "у отказа по закупкам есть причина")
    eq(ready["list"]["ready"], True, "список компаний с одной строкой готов")
    eq(ready["list"]["count"], 1, "в списке посчитана одна компания")
    eq(ready["base"]["ready"], False, "пустая база не готова")
    truthy(ready["base"]["why"], "у отказа по базе есть причина")

    # 2. Отсутствующий файл тоже отказ, а не падение.
    cfg_missing = {"sources": {"signals": "tenders", "tenders_file": "data/none.json",
                               "company_list": "data/none.csv"}}
    ready2 = available_sources(cfg_missing, base=work)
    eq(ready2["tenders"]["ready"], False, "нет файла — источник не готов")
    eq(ready2["list"]["ready"], False, "нет списка — источник не готов")
    truthy("none.json" in ready2["tenders"]["why"], "в причине назван путь файла")

    # 3. Выбор человека сильнее конфига.
    plan = build_plan(cfg, chosen="list", base=work)
    eq(plan.primary, "list", "выбранный список стал первым шагом")
    eq(len(plan.steps), 1, "в плане один шаг")
    eq(plan.steps[0].title, "Список компаний", "у шага человеческое название")
    truthy(plan.steps[0].cost, "у шага названа цена")
    truthy("Территория" in plan.summary(), "в сводке есть территория")

    # 4. Пустой выбор берет источник из конфига.
    plan2 = build_plan(cfg, base=work)
    eq(plan2.primary, "hh", "пустой выбор идет по конфигу")
    eq(plan2.steps[0].source, "hh", "первый шаг это вакансии")

    # 5. Недоступный источник дает отказ с причиной, а не тихую подмену.
    plan3 = build_plan(cfg_missing, chosen="tenders", base=work)
    eq(plan3.steps, [], "недоступный источник не попал в шаги")
    truthy(plan3.error, "отказ объяснен")
    truthy("Закупки" in plan3.error, "в отказе назван источник")

    # 6. Из двух выбранных работает готовый, причина второго в примечаниях.
    plan4 = build_plan(cfg, chosen=["base", "list"], base=work, base_ready=False)
    eq([s.source for s in plan4.steps], ["list"], "остался только готовый источник")
    truthy(any("База" in note or "база" in note for note in plan4.notes),
           "причина недоступной базы записана")
    eq(plan4.error, "", "план с одним рабочим шагом не считается ошибкой")

    # 7. Порядок по умолчанию: дешевое чтение раньше сети.
    plan5 = build_plan(cfg, chosen=["hh", "list"], base=work)
    eq([s.source for s in plan5.steps], ["list", "hh"], "дешевый шаг идет первым")

    # 8. Неизвестный источник не ломает план.
    plan6 = build_plan(cfg, chosen=["mars", "list"], base=work)
    eq([s.source for s in plan6.steps], ["list"], "неизвестный источник пропущен")
    truthy(any("mars" in note for note in plan6.notes), "про неизвестный сказано")

    # 9. Представление для интерфейса отдает шаги словарями.
    view = plan.as_view()
    truthy(isinstance(view["steps"], list), "шаги в виде списка")
    truthy(view["steps"][0]["source"], "у шага в словаре есть источник")
    truthy(view["steps"][0]["why"], "у шага в словаре есть причина")

    # 10. Пустой план говорит об этом прямо.
    empty = Plan()
    eq(empty.primary, "", "у пустого плана нет источника")
    truthy(empty.summary(), "пустой план объясняется словами")

    # 11. Шаг без источника не притворяется известным.
    step = Step(source="нечто")
    eq(step.title, "нечто", "неизвестный источник показывается как есть")
    eq(step.cost, "", "у неизвестного источника нет цены")

    # 12. Поиск в вебе доступен без файлов и идет раньше вакансий: сначала
    # находим пул, потом уточняем по вакансиям.
    eq(ready["web"]["ready"], True, "поиск в вебе не требует файла")
    truthy(ready["web"]["why"], "у поиска в вебе есть описание")
    plan7 = build_plan(cfg, chosen=["hh", "web"], base=work)
    eq([s.source for s in plan7.steps], ["web", "hh"], "веб идет раньше вакансий")
    eq(plan7.steps[0].title, "Поиск компаний в вебе", "у веба человеческое название")

    print(f"\nвсе проверки пройдены ({checks})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
