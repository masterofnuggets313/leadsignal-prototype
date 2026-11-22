"""План поиска: что опрашивать, в каком порядке и почему.

Зачем этот слой. Раньше выбор источника жил в одной ветке `if/elif` внутри
`webapp/runner.py`. Из-за этого нельзя было ответить на три вопроса, которые
человек задает до нажатия кнопки: что вообще доступно, почему доступно именно
это, и что произойдет, если источник пуст. Плюс `area`, `region` и `city`
жили в разных местах и один раз уже дали выдачу «Москва» с первой строкой из
Дагестана.

Здесь план это данные, а не код: список шагов с источником, параметрами и
человеческой причиной. Исполнение остается прежним, его делает `runner`.

Границы. Модуль не ходит в сеть и не знает про SQLite. Готовность базы
передается флагом `base_ready`, иначе `leadgen` начал бы зависеть от `webapp`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

# Порядок по умолчанию: сначала то, что уже лежит на диске и не стоит запросов,
# потом сеть. Человек может выбрать другой порядок, но по умолчанию дешевое
# идет раньше дорогого.
SOURCE_ORDER = ("base", "tenders", "list", "msp", "web", "hh")

SOURCE_TITLES = {
    "base": "Накопленная база",
    "tenders": "Закупки ЕИС",
    "list": "Список компаний",
    "msp": "Реестр ФНС",
    "web": "Поиск компаний в вебе",
    "hh": "Вакансии hh.ru",
}

# Сколько стоит шаг. Нужно, чтобы человек понимал цену кнопки «Найти»: закупки
# и база это чтение файла, hh и обход сайтов это десятки запросов.
SOURCE_COST = {
    "base": "0 запросов, чтение базы",
    "tenders": "0 запросов, чтение файла извещений",
    "list": "0 запросов, чтение файла списка",
    "msp": "2 запроса на страницу, до 50 записей за страницу",
    "web": "1 поисковый запрос, дальше обход найденных сайтов",
    "hh": "1 запрос на страницу вакансий, дальше обход сайтов",
}


@dataclass
class Step:
    """Один шаг плана."""

    source: str
    why: str = ""
    params: dict = field(default_factory=dict)

    @property
    def title(self) -> str:
        return SOURCE_TITLES.get(self.source, self.source)

    @property
    def cost(self) -> str:
        return SOURCE_COST.get(self.source, "")

    def as_view(self) -> dict:
        return {
            "source": self.source,
            "title": self.title,
            "why": self.why,
            "cost": self.cost,
            "params": dict(self.params),
        }


@dataclass
class Plan:
    """План поиска целиком."""

    steps: list[Step] = field(default_factory=list)
    query: str = ""
    region: str = ""
    city: str = ""
    error: str = ""
    notes: list[str] = field(default_factory=list)

    @property
    def primary(self) -> str:
        """Источник, который исполняется первым."""
        return self.steps[0].source if self.steps else ""

    def summary(self) -> str:
        """Строка для журнала прогона: что и в каком порядке пойдем."""
        if not self.steps:
            return self.error or "план пуст"
        titles = ", ".join(step.title for step in self.steps)
        where = self.city or self.region
        tail = f". Территория: {where}" if where else ". Территория: вся страна"
        return f"План: {titles}{tail}"

    def as_view(self) -> dict:
        return {
            "query": self.query,
            "region": self.region,
            "city": self.city,
            "error": self.error,
            "notes": list(self.notes),
            "steps": [step.as_view() for step in self.steps],
        }


def _file_has(path: str | Path, base: Path, loader) -> tuple[bool, int]:
    """Есть ли файл и сколько в нем записей. Ошибки чтения это «нет»."""
    target = Path(path)
    if not target.is_absolute():
        target = base / target
    if not target.exists():
        return False, 0
    try:
        return True, len(loader(target))
    except Exception:  # noqa: BLE001 — битый файл не должен ронять форму
        return False, 0


def available_sources(
    cfg: dict,
    base: Path | str = ".",
    base_ready: bool = False,
    base_count: int = 0,
) -> dict[str, dict]:
    """Что реально доступно прямо сейчас.

    Возвращает словарь «источник → готовность, причина, сколько записей».
    Недоступный источник остается в словаре с `ready: False` и причиной: форма
    должна показать его серым с объяснением, а не молча спрятать.
    """
    from . import tenders as tenders_mod
    from .companies import load_list

    base = Path(base)
    sources = cfg.get("sources") or {}
    out: dict[str, dict] = {}

    out["base"] = {
        "ready": bool(base_ready),
        "count": int(base_count or 0),
        "why": (
            f"в базе {base_count} компаний"
            if base_ready
            else "база пуста, сначала соберите хотя бы один раз"
        ),
    }

    tender_path = sources.get("tenders_file") or "data/tenders.json"
    ok, count = _file_has(tender_path, base, tenders_mod.load)
    out["tenders"] = {
        "ready": ok and count > 0,
        "count": count,
        "why": (
            f"{count} извещений в файле"
            if ok and count
            else f"нет собранных извещений: {tender_path}"
        ),
    }

    list_path = sources.get("company_list") or "data/companies.csv"
    ok, count = _file_has(list_path, base, load_list)
    out["list"] = {
        "ready": ok and count > 0,
        "count": count,
        "why": (
            f"{count} компаний в списке"
            if ok and count
            else f"список пуст или не найден: {list_path}"
        ),
    }

    # Поиск в вебе проверить без запроса нельзя, поэтому готовность означает
    # «включен и не требует файла». Если бэкенд не пустит, прогон скажет об
    # этом в причинах, а не покажет пустую выдачу без объяснения.
    out["msp"] = {
        "ready": True,
        "count": 0,
        "why": "официальные данные ФНС: ниша, субъект и ОКВЭД",
    }

    out["web"] = {
        "ready": True,
        "count": 0,
        "why": "поиск компаний по нише и территории",
    }

    # hh проверить без запроса нельзя, поэтому готовность это «не выключено
    # настройкой». Честнее показать возможный шаг, чем спрятать его.
    out["hh"] = {
        "ready": True,
        "count": 0,
        "why": "вакансии по запросу, нужен российский адрес",
    }
    return out


def build_plan(
    cfg: dict,
    query: str = "",
    region: str = "",
    city: str = "",
    chosen: str | list[str] = "",
    base: Path | str = ".",
    base_ready: bool = False,
    base_count: int = 0,
) -> Plan:
    """Собрать план из выбора человека и фактической готовности источников.

    `chosen` это источник из формы: одна строка или список. Пусто значит
    «как в конфиге». Выбранный, но недоступный источник дает ошибку с причиной,
    а не тихую подмену другим: подмена и была причиной вранья фильтра.
    """
    ready = available_sources(cfg, base=base, base_ready=base_ready, base_count=base_count)
    plan = Plan(query=query, region=region, city=city)

    if isinstance(chosen, str):
        wanted = [chosen] if chosen else []
    else:
        wanted = [item for item in chosen if item]

    if not wanted:
        configured = (cfg.get("sources") or {}).get("signals") or "hh"
        wanted = [configured]

    # Порядок: сначала то, что человек выбрал, потом остальное по умолчанию.
    ordered = [item for item in SOURCE_ORDER if item in wanted]
    ordered += [item for item in wanted if item not in SOURCE_ORDER]

    for source in ordered:
        state = ready.get(source)
        if state is None:
            plan.notes.append(f"источник {source} неизвестен, пропущен")
            continue
        if not state["ready"]:
            # Недоступный источник не роняет план целиком: если человек выбрал
            # два, работать должен тот, что готов. Причина остается в notes.
            plan.notes.append(f"{SOURCE_TITLES.get(source, source)}: {state['why']}")
            continue
        plan.steps.append(
            Step(
                source=source,
                why=state["why"],
                params={
                    "query": query,
                    "region": region,
                    "city": city,
                },
            )
        )

    if not plan.steps:
        plan.error = "; ".join(plan.notes) or "не выбран ни один источник"
    return plan
