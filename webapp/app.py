"""Веб-приложение прототипа: FastAPI + SQLite + статический фронтенд.

    python webapp/app.py            → http://127.0.0.1:8000
    python webapp/app.py --port 8080 --reload

Логика сбора живёт в runner.py и крутится в фоновом потоке; HTTP-слой только
читает базу и запускает прогоны. Именно поэтому интерфейс не подвисает.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
ROOT = BASE.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(ROOT))

import csv
import io
import time
from urllib.parse import parse_qs, quote

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile  # noqa: E402
from fastapi.responses import (  # noqa: E402
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

import auth  # noqa: E402
import store  # noqa: E402
import runner  # noqa: E402
from leadgen import icp as icp_mod  # noqa: E402
from leadgen import tenders as tenders_mod  # noqa: E402
from leadgen import importer  # noqa: E402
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
    # Файл из /api/list/upload: своя база клиента вместо data/companies.csv.
    list_file: str = Field(default="", max_length=200)


UPLOAD_DIR = ROOT / "data" / "uploads"
UPLOAD_MAX_BYTES = 2 * 1024 * 1024


@app.post("/api/list/upload")
async def upload_list(request: Request, file: UploadFile = File(...)) -> dict:
    """Принять CSV клиента: name, site, inn, city, segment, roles.

    Обязательна только name — остальное подтянется обходом сайта и ЕГРЮЛ.
    Файл кладётся в data/uploads и живёт рядом с остальными данными: так его
    видит прогон, и так он переживает перезапуск сервиса.
    """
    if not (file.filename or "").lower().endswith(".csv"):
        raise HTTPException(400, "нужен CSV-файл")
    raw = await file.read(UPLOAD_MAX_BYTES + 1)
    if len(raw) > UPLOAD_MAX_BYTES:
        raise HTTPException(413, "файл больше 2 МБ — разделите список на части")
    text = None
    for enc in ("utf-8-sig", "cp1251"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if not text:
        raise HTTPException(400, "файл не читается как UTF-8 или Windows-1251")

    reader = csv.DictReader(io.StringIO(text))
    fields = [(f or "").strip().lower() for f in (reader.fieldnames or [])]
    if "name" not in fields:
        raise HTTPException(400, "в CSV нет колонки name — по ней отбираются компании")
    rows = [row for row in reader if (row.get("name") or "").strip()]
    if not rows:
        raise HTTPException(400, "в файле нет ни одной строки с названием компании")

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    stem = "".join(ch for ch in Path(file.filename or "list").stem if ch.isalnum() or ch in "-_")[:40] or "list"
    target = UPLOAD_DIR / f"{stem}-{int(time.time())}.csv"
    target.write_text(text, encoding="utf-8-sig")
    _audit(request, "list.upload", "import", 0, f"{file.filename}: rows={len(rows)}")
    return {"file": target.name, "rows": len(rows), "columns": fields}




@app.post("/api/import/preview")
async def import_preview(file: UploadFile = File(...)) -> dict:
    """Колонки файла, авто-сопоставление и первые строки — для формы импорта."""
    raw = await file.read(UPLOAD_MAX_BYTES + 1)
    if len(raw) > UPLOAD_MAX_BYTES:
        raise HTTPException(413, "файл больше 2 МБ — разделите список на части")
    try:
        columns, rows = importer.read_table(file.filename or "list.csv", raw)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {
        "columns": columns,
        "mapping": importer.auto_map(columns),
        "fields": importer.FIELDS,
        "preview": [{c: r.get(c, "") for c in columns} for r in rows[:5]],
        "rows": len(rows),
        "format": (Path(file.filename or "").suffix.lower().lstrip(".") or "csv"),
    }


@app.post("/api/import/run")
async def import_run(request: Request, file: UploadFile = File(...), mapping: str = Form("{}")) -> dict:
    """Импорт: проверить, отсеять дубли, сохранить нормализованный CSV и отчёт."""
    raw = await file.read(UPLOAD_MAX_BYTES + 1)
    if len(raw) > UPLOAD_MAX_BYTES:
        raise HTTPException(413, "файл больше 2 МБ — разделите список на части")
    try:
        mapping_dict = json.loads(mapping or "{}")
        if not isinstance(mapping_dict, dict):
            raise ValueError("mapping должен быть объектом")
    except ValueError as exc:
        raise HTTPException(400, f"mapping — некорректный JSON: {exc}")
    try:
        result = importer.build_import(
            file.filename or "list.csv", raw, mapping_dict,
            existing_keys=store.existing_company_keys(_email(request)),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    stamp = int(time.time() * 1000)
    target = UPLOAD_DIR / f"import-{stamp}.csv"
    target.write_text(importer.rows_to_csv(result["normalized_rows"]), encoding="utf-8-sig")
    report_target = UPLOAD_DIR / f"import-{stamp}-report.csv"
    report_target.write_text(importer.report_to_csv(result["report"]), encoding="utf-8-sig")

    import_id = store.add_import(
        filename=file.filename or "", file=target.name, mapping=mapping_dict,
        rows=result["rows"], loaded=result["loaded"], duplicates=result["duplicates"],
        errors=result["errors"], report_file=report_target.name, owner=_email(request),
    )
    _audit(request, "import.run", "import", import_id,
           f"{file.filename or ''}: rows={result['rows']}, loaded={result['loaded']}")
    return {
        "id": import_id, "file": target.name, "rows": result["rows"],
        "loaded": result["loaded"], "duplicates": result["duplicates"],
        "errors": result["errors"], "report": result["report"][:50],
        "report_url": f"/api/import/report/{import_id}",
    }


@app.get("/api/import/history")
def import_history(request: Request) -> list[dict]:
    return store.list_imports(email=_email(request))


@app.get("/api/import/report/{import_id}")
def import_report(import_id: int, request: Request) -> FileResponse:
    record = store.get_import(import_id)
    if not record or (record.get("owner") or "") not in ("", _email(request)):
        raise HTTPException(404, "импорт не найден")
    name = record.get("report_file") or ""
    path = UPLOAD_DIR / name
    if not name or not path.exists():
        raise HTTPException(404, "отчёт не найден")
    _audit(request, "import.report", "import", import_id)
    return FileResponse(path, media_type="text/csv", filename=f"import-{import_id}-errors.csv")


@app.on_event("startup")
def _startup() -> None:
    store.init_db()
    store.seed_sources()
    store.recover_jobs()
    auth.init()
    # Прогон, переживший падение процесса, навсегда остается в running, и
    # интерфейс опрашивает его бесконечно. В свежем процессе идти нечему.
    store.recover_interrupted_runs()


# Что открыто без входа. Список короткий и явный: всё остальное, включая
# каждый маршрут /api, требует куку. Забыть закрыть новый маршрут нельзя —
# он закрыт по умолчанию, открывать приходится руками.
OPEN_PATHS = ("/login", "/api/health", "/favicon.ico")

def _email(request: Request) -> str:
    """Почта текущего пользователя — её ставит middleware после проверки куки."""
    return getattr(request.state, "email", "") or ""


def _audit(request: Request, action: str, entity: str = "", entity_id=None,
           detail: str = "") -> None:
    store.log_action(_email(request), action, entity, entity_id, detail)



@app.middleware("http")
async def _require_login(request: Request, call_next):
    path = request.url.path
    if path.startswith("/static") or path in OPEN_PATHS:
        return await call_next(request)

    email = auth.read_token(request.cookies.get(auth.COOKIE_NAME, ""))
    if not email:
        # API отвечает кодом, а не страницей: fetch получит понятный 401,
        # а не HTML логина, который он попытается разобрать как JSON.
        if path.startswith("/api/"):
            return JSONResponse({"detail": "нужен вход"}, status_code=401)
        return RedirectResponse("/login", status_code=303)

    request.state.email = email
    response = await call_next(request)
    # Продукт не должен находиться поиском: домен общий с рабочим сайтом,
    # и попадание в индекс Яндекса означало бы публичную ссылку на базу.
    response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    return response


LOGIN_PAGE = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>Вход — LeadSignal</title>
<style>
  :root { color-scheme: dark; }
  body { margin:0; min-height:100vh; display:grid; place-items:center;
         background:#14161a; color:#e8eaed;
         font:15px/1.5 -apple-system,Segoe UI,Roboto,sans-serif; }
  form { width:min(360px,92vw); background:#1b1e24; border:1px solid #2a2f38;
         border-radius:14px; padding:28px; }
  h1 { margin:0 0 4px; font-size:18px; font-weight:500; }
  p.sub { margin:0 0 22px; color:#8b93a1; font-size:13px; }
  label { display:block; margin:0 0 6px; font-size:12px; color:#8b93a1; }
  input { width:100%; box-sizing:border-box; padding:10px 12px; margin-bottom:16px;
          background:#12151a; border:1px solid #2f3641; border-radius:8px;
          color:#e8eaed; font-size:14px; }
  input:focus { outline:none; border-color:#4a5568; }
  button { width:100%; padding:11px; border:0; border-radius:8px; cursor:pointer;
           background:#3b6ef0; color:#fff; font-size:14px; font-weight:500; }
  button:hover { background:#4a7bf5; }
  .err { background:#3a1d21; border:1px solid #6b2b33; color:#f2a6ae;
         padding:9px 12px; border-radius:8px; font-size:13px; margin-bottom:16px; }
</style></head><body>
<form method="post" action="/login">
  <h1>LeadSignal</h1>
  <p class="sub">Доступ по приглашению</p>
  {error}
  <label for="email">Почта</label>
  <input id="email" name="email" type="email" autocomplete="username" required
         value="{email}" autofocus>
  <label for="password">Пароль</label>
  <input id="password" name="password" type="password" autocomplete="current-password" required>
  <button type="submit">Войти</button>
</form></body></html>"""


def _login_page(error: str = "", email: str = "", status: int = 200) -> HTMLResponse:
    block = f'<div class="err">{error}</div>' if error else ""
    safe_email = (email or "").replace('"', "&quot;").replace("<", "&lt;")
    return HTMLResponse(
        LOGIN_PAGE.replace("{error}", block).replace("{email}", safe_email),
        status_code=status,
    )


@app.get("/login")
def login_form() -> HTMLResponse:
    return _login_page()


@app.post("/login")
async def login_submit(request: Request):
    """Вход по форме. Тело разбирается вручную: python-multipart ради двух
    полей тянуть не хочется, а `application/x-www-form-urlencoded` — это
    обычная строка, которую стандартная библиотека разбирает без зависимостей.
    """
    raw = (await request.body()).decode("utf-8", "replace")
    form = parse_qs(raw)
    email = (form.get("email") or [""])[0]
    password = (form.get("password") or [""])[0]

    allowed, wait = auth.login_allowed(email)
    if not allowed:
        return _login_page(
            f"Слишком много попыток. Попробуйте через {wait // 60 + 1} мин.",
            email,
            status=429,
        )

    if not auth.check_credentials(email, password):
        auth.note_fail(email)
        return _login_page("Неверная почта или пароль", email, status=401)

    auth.clear_fails(email)
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(
        auth.COOKIE_NAME,
        auth.make_token(email),
        max_age=auth.SESSION_TTL,
        httponly=True,
        samesite="lax",
        # Secure включается только на https: иначе локальный запуск по
        # http перестанет пускать, а браузер молча выбросит куку.
        secure=(
            request.url.scheme == "https"
            or request.headers.get("x-forwarded-proto", "").split(",")[0].strip() == "https"
        ),
        path="/",
    )
    return response


@app.get("/logout")
def logout() -> RedirectResponse:
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(auth.COOKIE_NAME, path="/")
    return response


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
def health() -> dict:
    return {"ok": True, "db": store.DB_PATH.name}


@app.get("/api/runs")
def runs(request: Request) -> list[dict]:
    return store.list_runs(_email(request))


@app.get("/api/runs/latest")
def latest(request: Request) -> dict:
    run_id = store.latest_run_id(_email(request))
    if run_id is None:
        return {"run": None, "stats": None}
    run = store.get_run(run_id)
    return {"run": run, "stats": store.stats(run_id)}


@app.get("/api/runs/{run_id}")
def get_run(run_id: int, request: Request) -> dict:
    if not store.run_visible(run_id, _email(request)):
        raise HTTPException(404, "прогон не найден")
    run = store.get_run(run_id)
    if not run:
        raise HTTPException(404, "прогон не найден")
    return {"run": run, "stats": store.stats(run_id)}


@app.post("/api/runs/{run_id}/cancel")
def cancel_run(run_id: int, request: Request) -> dict:
    """Остановить прогон: цикл проверит флаг на следующей компании."""
    if not store.run_visible(run_id, _email(request)):
        raise HTTPException(404, "прогон не найден")
    run = store.get_run(run_id)
    if not run:
        raise HTTPException(404, "прогон не найден")
    with store.connect() as conn:
        conn.execute(
            "UPDATE runs SET status = 'cancelled' WHERE id = ? AND status = 'running'",
            (int(run_id),),
        )
    store.cancel_run_jobs(run_id)
    _audit(request, "run.cancel", "run", run_id)
    return {"ok": True, "run_id": run_id}


@app.get("/api/runs/{run_id}/jobs")
def run_jobs(run_id: int, request: Request) -> dict:
    """Задания обработки прогона: статусы, попытки, ошибки."""
    if not store.run_visible(run_id, _email(request)):
        raise HTTPException(404, "прогон не найден")
    return {"stats": store.job_stats(run_id), "jobs": store.list_jobs(run_id, limit=500)}


@app.get("/api/runs/{run_id}/leads")
def leads(run_id: int, request: Request) -> list[dict]:
    if not store.run_visible(run_id, _email(request)) or not store.get_run(run_id):
        raise HTTPException(404, "прогон не найден")
    rows = store.list_leads(run_id)
    index = _notice_index()
    return [_attach_notice(row, index) for row in rows]


@app.get("/api/audit")
def audit(request: Request, limit: int = 100) -> list[dict]:
    """История действий текущего пользователя."""
    return store.list_audit(_email(request), min(max(limit, 1), 500))


@app.get("/api/sources")
def sources_list() -> list[dict]:
    """Реестр источников: статус, лимиты, стоимость, статистика обращений."""
    return store.list_sources()


@app.get("/api/geo")
def geo() -> dict:
    """Регионы и города для формы поиска.

    Города — из справочника data/cities.json (85 субъектов, ~1100 городов).
    Раньше список строился только по извещениям ЕИС: на регион выходило 1–3
    города, и выбрать в форме было нечего. Извещения подмешиваем сверху —
    если в них есть город, которого нет в справочнике.
    """
    cities: dict[str, set[str]] = {}
    ref = ROOT / "data" / "cities.json"
    if ref.exists():
        try:
            for region, names in json.loads(ref.read_text(encoding="utf-8")).items():
                cities[region] = set(names)
        except (ValueError, OSError):
            cities = {}

    cfg = load_config()
    target = Path((cfg.get("sources") or {}).get("tenders_file") or "data/tenders.json")
    if not target.is_absolute():
        target = ROOT / target
    for notice in tenders_mod.load(target):
        if not notice.region:
            continue
        bucket = cities.setdefault(notice.region, set())
        if notice.city:
            bucket.add(notice.city)

    return {
        "regions": sorted(cities.keys()),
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
def start_run(payload: RunRequest, request: Request) -> dict:
    try:
        run_id = runner.start_in_background(
            owner=_email(request),
            query=payload.query,
            area=payload.area,
            pages=payload.pages,
            min_strength=payload.min_strength,
            limit=payload.limit,
            mode=payload.mode,
            source=payload.source,
            region=payload.region,
            city=payload.city,
            list_file=_resolve_upload(payload.list_file),
        )
    except runner.RunBusy as exc:
        # 409, а не 500: это не сбой, а занятость. Клиент должен увидеть
        # причину, а не «внутренняя ошибка сервера».
        raise HTTPException(409, str(exc)) from exc
    _audit(request, "run.start", "run", run_id, f"{payload.source}: {payload.query[:80]}")
    return {"run_id": run_id}


def _resolve_upload(name: str) -> str:
    """Путь к загруженному списку. Только внутри data/uploads, без ../."""
    if not name:
        return ""
    candidate = (UPLOAD_DIR / Path(name).name).resolve()
    if not candidate.exists() or candidate.parent != UPLOAD_DIR.resolve():
        raise HTTPException(404, "загруженный список не найден — загрузите файл заново")
    return str(candidate)


@app.get("/api/leads/{company_id}")
def lead(company_id: int, request: Request) -> dict:
    owner = store.company_run_owner(company_id)
    if owner not in ("", _email(request)):
        raise HTTPException(404, "компания не найдена")
    data = store.get_lead(company_id)
    if not data:
        raise HTTPException(404, "компания не найдена")
    _audit(request, "lead.view", "company", company_id)
    return _attach_notice(data, _notice_index())


def _attachment_name(query: str, ext: str = ".csv") -> str:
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
    name = f"base-{ascii_stem}{ext}"
    pretty = quote(f"base-{stem}{ext}", safe="")
    return f'attachment; filename="{name}"; filename*=UTF-8\'\'{pretty}'


@app.get("/api/base")
def base_state(request: Request) -> dict:
    """Что уже накоплено в базе — без привязки к конкретному прогону.

    Отвечает на вопрос «сколько у нас есть на самом деле»: строк в таблице
    компаний больше, чем компаний, потому что каждый прогон пишет свою.
    """
    base_cfg = (load_config().get("base") or {})
    ttl_days = int(base_cfg.get("ttl_days", 14)) if base_cfg.get("enabled", True) else 0
    data = store.base_overview(ttl_days=ttl_days or 14, owner=_email(request))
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
def export_base(request: Request, query: str = "", limit: int = 500, format: str = "csv", run_id: int = 0):
    """База ЛПР по запросу: строка — человек, колонки — каналы.

    Это тот самый ответ, ради которого всё делается: «дай базу по нише».
    `format=json` — для интерфейса, `csv` — то, что уходит клиенту.
    `run_id` выгружает ровно тот прогон, который открыт на экране.
    """
    limit = max(1, min(limit, 5000))
    rows = store.export_rows(query=query, limit=limit, run_id=run_id, owner=_email(request))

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
                # Рабочий номер отдела — отдельная цифра. Смешивать его с
                # личным значит снова обещать «звонок человеку», когда на том
                # конце приёмная.
                "with_work_phone": sum(
                    1 for r in rows if r.get("phone_owner") == "рабочий"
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

    _audit(request, "export.csv", "run" if run_id else "base", run_id or 0, f"query={query[:80]}, rows={len(rows)}")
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


class ExportSelected(BaseModel):
    ids: list[int] = Field(default_factory=list)


@app.get("/api/export/xlsx")
def export_xlsx_base(request: Request, query: str = "", limit: int = 500, run_id: int = 0):
    """XLSX-выгрузка: отдельные листы по ТЗ — компании, люди, связи, контакты,
    доказательства, источники, ошибки обработки."""
    limit = max(1, min(limit, 5000))
    content = store.export_xlsx(query=query, limit=limit, run_id=run_id, owner=_email(request))
    _audit(request, "export.xlsx", "run" if run_id else "base", run_id or 0, f"query={query[:80]}")
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": _attachment_name(query, ".xlsx")},
    )


@app.post("/api/export/selected/xlsx")
def export_selected_xlsx(payload: ExportSelected, request: Request) -> Response:
    """XLSX ровно по выбранным на экране строкам."""
    ids = [int(i) for i in payload.ids if int(i) > 0][:5000]
    if not ids:
        raise HTTPException(400, "нет выбранных строк")
    content = store.export_xlsx(ids=ids, limit=max(len(ids), 1), owner=_email(request))
    _audit(request, "export.selected.xlsx", "base", len(ids), f"ids={len(ids)}")
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": _attachment_name("экран", ".xlsx")},
    )


@app.post("/api/export/selected")
def export_selected(payload: ExportSelected, request: Request) -> Response:
    """Выгрузка ровно тех строк, что на экране.

    Клиент присылает id после всех фильтров, а не набор условий. Повторять
    фильтрацию на сервере значило бы завести вторую копию правил, и однажды
    файл разошёлся бы с таблицей — ровно та болезнь, от которой избавлялись
    в фильтре «ниша + город».
    """
    ids = [int(i) for i in payload.ids if int(i) > 0][:5000]
    rows = store.export_rows(ids=ids, limit=max(len(ids), 1), owner=_email(request)) if ids else []
    _audit(request, "export.selected.csv", "base", len(ids), f"ids={len(ids)}, rows={len(rows)}")

    buffer = io.StringIO()
    buffer.write("\ufeff")
    writer = csv.writer(buffer, delimiter=";")
    writer.writerow([title for _, title in store.EXPORT_COLUMNS])
    for row in rows:
        writer.writerow([row.get(key, "") for key, _ in store.EXPORT_COLUMNS])

    return Response(
        content=buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": _attachment_name("экран")},
    )


class SavedViewRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    filters: dict = Field(default_factory=dict)


@app.get("/api/views")
def list_views(request: Request) -> dict:
    """Сохранённые выборки текущего пользователя."""
    return {"items": store.list_views(getattr(request.state, "email", ""))}


@app.post("/api/views")
def create_view(payload: SavedViewRequest, request: Request) -> dict:
    try:
        view_id = store.save_view(
            getattr(request.state, "email", ""), payload.name, payload.filters
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "id": view_id}


@app.delete("/api/views/{view_id}")
def delete_view(view_id: int, request: Request) -> dict:
    ok = store.delete_view(getattr(request.state, "email", ""), view_id)
    return {"ok": ok}


@app.post("/api/verdicts")
def save_verdict(payload: VerdictRequest, request: Request) -> JSONResponse:
    """Ручное решение по каналу: «тот» или «не тот».

    Нужно, чтобы работа не делалась дважды: «не тот» больше не показывается,
    «тот» поднимается до подтверждённого.
    """
    if payload.company_id and not store.run_visible(payload.company_id, _email(request)):
        raise HTTPException(404, "компания не найдена")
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
    _audit(request, "verdict.save", "company", payload.company_id or 0,
           f"{payload.verdict}:{payload.kind}")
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
def update_status(company_id: int, payload: StatusRequest, request: Request) -> JSONResponse:
    if not store.run_visible(company_id, _email(request)):
        raise HTTPException(404, "компания не найдена")
    try:
        store.set_status(company_id, payload.value)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    _audit(request, "status.update", "company", company_id, payload.value)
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
