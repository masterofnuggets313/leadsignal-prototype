"""Веб-приложение прототипа: FastAPI + SQLite + статический фронтенд.

    python webapp/app.py            → http://127.0.0.1:8000
    python webapp/app.py --port 8080 --reload

Логика сбора живёт в runner.py и крутится в фоновом потоке; HTTP-слой только
читает базу и запускает прогоны. Именно поэтому интерфейс не подвисает.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
ROOT = BASE.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(ROOT))

import csv
import io
from urllib.parse import quote

from fastapi import FastAPI, HTTPException  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse, Response  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

import store  # noqa: E402
import runner  # noqa: E402
from leadgen import icp as icp_mod  # noqa: E402
from leadgen import tenders as tenders_mod  # noqa: E402
from leadgen.orchestrator import available_sources, build_plan  # noqa: E402
from leadgen.pipeline import load_config  # noqa: E402

app = FastAPI(title="Лидогенератор — прототип", docs_url="/api/docs")

STATIC = BASE / "static"

# Номер извещения лежит в ссылке на закупку: отдельного поля в базе нет, а
# выдумывать колонку ради одного источника дороже, чем разобрать URL. Сам разбор
# и сборка карточки живут в leadgen/tenders.py, чтобы их можно было проверить
# тестом без поднятия веб-сервера.
def _notice_index() -> dict[str, dict]:
    """Извещения из файла сбора: номер → то, что нужно в карточке лида.

    Читаем на каждый запрос, а не держим в памяти. Файл небольшой, зато после
    пересборки закупок не надо перезапускать сервер и объяснять, почему в
    карточке старые данные.
    """
    cfg = load_config()
    target = Path((cfg.get("sources") or {}).get("tenders_file") or "data/tenders.json")
    if not target.is_absolute():
        target = ROOT / target
    return tenders_mod.card_index(tenders_mod.load(target))


def _attach_notice(row: dict, index: dict[str, dict]) -> dict:
    """Подставить извещение в строку лида. Нет файла — строку не трогаем."""
    return tenders_mod.attach_notice(row, index)


class RunRequest(BaseModel):
    # Для закупок пустая строка означает «все ниши»: человек может хотеть
    # посмотреть всю собранную базу, а не одну нишу.
    query: str = Field(default="руководитель отдела продаж", max_length=200)
    area: str = Field(default="msk", pattern="^(msk|ru)$")
    pages: int = Field(default=3, ge=1, le=10)
    min_strength: str = Field(default="warm", pattern="^(hot|warm|weak|micro)$")
    # Потолок поднят до 200: собранная база закупок больше 40 заказчиков, и
    # обрезать демо на середине ниш бессмысленно.
    limit: int = Field(default=10, ge=1, le=200)
    # auto — сбор с переиспользованием базы, base — только выдача из базы,
    # collect — собрать заново, не глядя в базу.
    mode: str = Field(default="auto", pattern="^(auto|base|collect)$")
    # Откуда брать компании. Пусто — как в конфиге. Явный выбор нужен, чтобы
    # закупки не подмешивались в обычный поиск: раньше режим задавался только
    # строкой в config.yaml, и человек видел в выдаче не то, что искал.
    # web это поиск компаний в вебе по нише и территории: единственный
    # источник, который находит пул, а не разбирает готовый список.
    source: str = Field(default="", pattern="^(|hh|list|tenders|base|web|msp)$")
    # Территория отдельно от area: area это грубый выбор hh (Москва или вся
    # Россия), а регион и город это то, что человек видит в форме. Для закупок
    # они отбирают заказчиков по адресу из извещения.
    region: str = Field(default="", max_length=120)
    city: str = Field(default="", max_length=120)


@app.on_event("startup")
def _startup() -> None:
    store.init_db()
    # Прогон, переживший падение процесса, навсегда остается в running, и
    # интерфейс опрашивает его бесконечно. В свежем процессе идти нечему.
    store.recover_interrupted_runs()


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
def health() -> dict:
    return {"ok": True, "db": store.DB_PATH.name}


@app.get("/api/runs")
def runs() -> list[dict]:
    return store.list_runs()


@app.get("/api/runs/latest")
def latest() -> dict:
    run_id = store.latest_run_id()
    if run_id is None:
        return {"run": None, "stats": None}
    run = store.get_run(run_id)
    return {"run": run, "stats": store.stats(run_id)}


@app.get("/api/runs/{run_id}")
def get_run(run_id: int) -> dict:
    run = store.get_run(run_id)
    if not run:
        raise HTTPException(404, "прогон не найден")
    return {"run": run, "stats": store.stats(run_id)}


@app.get("/api/runs/{run_id}/leads")
def leads(run_id: int) -> list[dict]:
    if not store.get_run(run_id):
        raise HTTPException(404, "прогон не найден")
    rows = store.list_leads(run_id)
    index = _notice_index()
    return [_attach_notice(row, index) for row in rows]


@app.get("/api/geo")
def geo() -> dict:
    """Регионы и города для формы поиска.

    Список строится по собранным извещениям, а не по справочнику субъектов:
    предлагать регион, которого в базе нет, значит обещать пустую выдачу.
    """
    cfg = load_config()
    target = Path((cfg.get("sources") or {}).get("tenders_file") or "data/tenders.json")
    if not target.is_absolute():
        target = ROOT / target
    regions: set[str] = set()
    cities: dict[str, set[str]] = {}
    for notice in tenders_mod.load(target):
        if not notice.region:
            continue
        regions.add(notice.region)
        if notice.city:
            cities.setdefault(notice.region, set()).add(notice.city)
    return {
        "regions": sorted(regions),
        "cities": {region: sorted(names) for region, names in sorted(cities.items())},
    }


class IcpRequest(BaseModel):
    """Описание продукта для разбора в портрет клиента."""

    text: str = Field(default="", max_length=4000)
    product: str = Field(default="", max_length=200)


@app.post("/api/icp")
def icp_view(payload: IcpRequest) -> dict:
    """Разобрать описание продукта в портрет клиента.

    Возвращает отрасли, роли, боли, поводы, стоп-признаки и готовые запросы для
    поиска. Человек это читает и правит: портрет, который нельзя поправить,
    через день становится неправдой, а выглядит как настройка.
    """
    portrait = icp_mod.from_description(payload.text, payload.product)
    view = portrait.as_view()
    view["queries"] = portrait.search_queries()
    return view


@app.get("/api/plan")
def plan_view(query: str = "", region: str = "", city: str = "", source: str = "") -> dict:
    """Что доступно для поиска и в каком порядке пойдет прогон.

    Форма спрашивает это до нажатия кнопки: недоступный источник должен быть
    серым с причиной, а не исчезать из списка. Иначе человек выбирает «Закупки
    ЕИС», получает отказ и не понимает, что файл извещений не собран.
    """
    cfg = load_config()
    base_count = store.count_base_companies()
    plan = build_plan(
        cfg,
        query=query,
        region=region,
        city=city,
        chosen=source,
        base=ROOT,
        base_ready=base_count > 0,
        base_count=base_count,
    )
    view = plan.as_view()
    view["available"] = available_sources(
        cfg, base=ROOT, base_ready=base_count > 0, base_count=base_count
    )
    return view


@app.post("/api/runs")
def start_run(payload: RunRequest) -> dict:
    try:
        run_id = runner.start_in_background(
            query=payload.query,
            area=payload.area,
            pages=payload.pages,
            min_strength=payload.min_strength,
            limit=payload.limit,
            mode=payload.mode,
            source=payload.source,
            region=payload.region,
            city=payload.city,
        )
    except runner.RunBusy as exc:
        # 409, а не 500: это не сбой, а занятость. Клиент должен увидеть
        # причину, а не «внутренняя ошибка сервера».
        raise HTTPException(409, str(exc)) from exc
    return {"run_id": run_id}


@app.get("/api/leads/{company_id}")
def lead(company_id: int) -> dict:
    data = store.get_lead(company_id)
    if not data:
        raise HTTPException(404, "компания не найдена")
    return _attach_notice(data, _notice_index())


def _attachment_name(query: str) -> str:
    """Заголовок Content-Disposition для выгрузки.

    Имя файла собирается из запроса, а запрос бывает кириллицей. Starlette
    кодирует заголовки в latin-1, и на выгрузке по нише «клининг» ручка
    падала с UnicodeEncodeError, отдавая 500 вместо файла. Поэтому в filename
    идет ASCII-версия, а настоящее имя — в filename* по RFC 5987.
    """
    stem = query.strip().replace(" ", "-")[:40] or "all"
    ascii_stem = "".join(
        ch if ch.isascii() and (ch.isalnum() or ch in "-_") else "_" for ch in stem
    ).strip("-_")
    # Если в запросе только кириллица, от запасного имени остаются дефисы.
    # Тогда нейтральное «export»: пустое имя браузер тоже поймет, но файл
    # получит имя без единого признака того, что это выгрузка.
    if not any(ch.isalnum() for ch in ascii_stem):
        ascii_stem = "export"
    name = f"base-{ascii_stem}.csv"
    pretty = quote(f"base-{stem}.csv", safe="")
    return f'attachment; filename="{name}"; filename*=UTF-8\'\'{pretty}'


@app.get("/api/base")
def base_state() -> dict:
    """Что уже накоплено в базе — без привязки к конкретному прогону.

    Отвечает на вопрос «сколько у нас есть на самом деле»: строк в таблице
    компаний больше, чем компаний, потому что каждый прогон пишет свою.
    """
    base_cfg = (load_config().get("base") or {})
    ttl_days = int(base_cfg.get("ttl_days", 14)) if base_cfg.get("enabled", True) else 0
    data = store.base_overview(ttl_days=ttl_days or 14)
    data["ttl_days"] = ttl_days
    return data


class StatusRequest(BaseModel):
    value: str


class VerdictRequest(BaseModel):
    kind: str
    value: str
    verdict: str
    person_name: str = ""
    company: str = ""
    # Номер карточки, к которой относится решение. Без него отметка жила бы
    # только в таблице решений и доезжала до карточки лишь в следующем прогоне:
    # человек нажал «тот», а рядом по-прежнему «вероятно».
    company_id: int | None = None


@app.get("/api/export")
def export_base(query: str = "", limit: int = 500, format: str = "csv", run_id: int = 0):
    """База ЛПР по запросу: строка — человек, колонки — каналы.

    Это тот самый ответ, ради которого всё делается: «дай базу по нише».
    `format=json` — для интерфейса, `csv` — то, что уходит клиенту.
    `run_id` выгружает ровно тот прогон, который открыт на экране.
    """
    limit = max(1, min(limit, 5000))
    rows = store.export_rows(query=query, limit=limit, run_id=run_id)

    if format == "json":
        return {
            "rows": rows,
            "columns": [{"key": key, "title": title} for key, title in store.EXPORT_COLUMNS],
            "stats": {
                "rows": len(rows),
                "with_person": sum(1 for r in rows if r["person"]),
                "with_phone": sum(1 for r in rows if r.get("phone")),
                # Личный номер и номер компании — разные вещи. Первый означает
                # звонок человеку, второй разговор с reception, и клиент должен
                # видеть пропорцию до того, как начнет обзвон.
                "with_personal_phone": sum(
                    1 for r in rows if r.get("phone_owner") == "личный"
                ),
                "with_company_phone": sum(
                    1 for r in rows if r.get("phone_owner") == "компании"
                ),
                "with_telegram": sum(1 for r in rows if r["telegram"]),
                "with_email": sum(1 for r in rows if r["email"]),
                "with_socials": sum(1 for r in rows if r["socials"]),
                "hot": sum(1 for r in rows if r.get("tier") == "Горячий"),
                "warm": sum(1 for r in rows if r.get("tier") == "Тёплый"),
            },
        }

    buffer = io.StringIO()
    # BOM нужен Excel: без него кириллица открывается кракозябрами.
    buffer.write("\ufeff")
    writer = csv.writer(buffer, delimiter=";")
    writer.writerow([title for _, title in store.EXPORT_COLUMNS])
    for row in rows:
        writer.writerow([row.get(key, "") for key, _ in store.EXPORT_COLUMNS])

    return Response(
        content=buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": _attachment_name(query)},
    )


@app.post("/api/verdicts")
def save_verdict(payload: VerdictRequest) -> JSONResponse:
    """Ручное решение по каналу: «тот» или «не тот».

    Нужно, чтобы работа не делалась дважды: «не тот» больше не показывается,
    «тот» поднимается до подтверждённого.
    """
    try:
        store.save_verdict(
            payload.kind, payload.value, payload.verdict,
            person_name=payload.person_name, company=payload.company,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    # Решение применяется к карточке сразу, а не в следующем прогоне. Иначе
    # экран спорит сам с собой: строка канала помечена подтвержденной, а статус
    # человека и потенциал компании остались прежними.
    removed = promoted = 0
    if payload.company_id:
        removed, promoted = store.apply_verdicts_to_company(
            payload.company_id, store.get_verdicts()
        )
    return JSONResponse(
        {"ok": True, "verdict": payload.verdict, "removed": removed, "promoted": promoted}
    )


@app.get("/api/verdicts")
def list_verdicts() -> dict:
    rows = store.get_verdicts()
    return {
        "total": len(rows),
        "yes": sum(1 for v in rows.values() if v == "yes"),
        "no": sum(1 for v in rows.values() if v == "no"),
        "precision": store.precision_by_source(),
        "items": [{"kind": k, "value": v, "verdict": d} for (k, v), d in rows.items()],
    }


@app.post("/api/leads/{company_id}/status")
def update_status(company_id: int, payload: StatusRequest) -> JSONResponse:
    try:
        store.set_status(company_id, payload.value)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return JSONResponse({"ok": True, "status": payload.value})


@app.get("/api/labels")
def labels() -> dict:
    return store.STATUS_LABELS


app.mount("/static", StaticFiles(directory=STATIC), name="static")


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="Веб-прототип лидогенератора")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args()

    store.init_db()
    print(f"\n  Прототип запущен: http://{args.host}:{args.port}\n")
    uvicorn.run("app:app" if args.reload else app, host=args.host, port=args.port,
                reload=args.reload, log_level="warning")


if __name__ == "__main__":
    main()
