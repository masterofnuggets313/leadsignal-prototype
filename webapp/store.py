"""Хранилище прототипа: SQLite, схема и запросы.

Почему SQLite, а не Postgres: прототип запускается одной командой на ноутбуке,
без docker и без пароля. Схема при этом уже продуктовая — при переезде на
Postgres меняется строка подключения, а не модель данных.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from datetime import datetime
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent / "data.sqlite3"

log = logging.getLogger(__name__)

from leadgen import contact_status  # noqa: E402
from leadgen import phones  # noqa: E402
from leadgen import tier as tier_mod  # noqa: E402
from leadgen.models import CHANNEL_ORDER  # noqa: E402
from leadgen.providers import EGRUL_SEARCH_URL  # noqa: E402

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    query           TEXT NOT NULL,
    area            TEXT NOT NULL,
    pages           INTEGER NOT NULL,
    min_strength    TEXT NOT NULL,
    status          TEXT NOT NULL,
    note            TEXT DEFAULT '',
    created_at      TEXT NOT NULL,
    finished_at     TEXT DEFAULT '',
    companies_total INTEGER DEFAULT 0,
    people_total    INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS companies (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id            INTEGER NOT NULL REFERENCES runs(id),
    name              TEXT NOT NULL,
    domain            TEXT DEFAULT '',
    industry          TEXT DEFAULT '',
    size              TEXT DEFAULT '',
    rating            REAL,
    rating_count      INTEGER,
    total_open        INTEGER,
    trigger_vacancies INTEGER DEFAULT 0,
    trigger_share     REAL,
    strength          TEXT DEFAULT '',
    employer_id       TEXT DEFAULT '',
    site_url          TEXT DEFAULT '',
    vacancy_url       TEXT DEFAULT '',
    address           TEXT DEFAULT '',
    accredited_it     INTEGER DEFAULT 0,
    roles             TEXT DEFAULT '',
    profile_ok        INTEGER DEFAULT 0,
    inn               TEXT DEFAULT '',
    legal_name        TEXT DEFAULT '',
    legal_status      TEXT DEFAULT '',
    director_name     TEXT DEFAULT '',
    director_post     TEXT DEFAULT '',
    entity_confirmed  INTEGER DEFAULT 0,
    egrul_note        TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS people (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id     INTEGER NOT NULL REFERENCES companies(id),
    full_name      TEXT NOT NULL,
    role           TEXT DEFAULT '',
    role_class     TEXT DEFAULT 'unknown',
    score          REAL DEFAULT 0,
    verdict        TEXT DEFAULT 'no',
    sources_agree  INTEGER DEFAULT 0,
    reasons        TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS company_channels (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    kind        TEXT NOT NULL,
    value       TEXT NOT NULL,
    source_kind TEXT DEFAULT '',
    source_url  TEXT DEFAULT '',
    is_valid    INTEGER DEFAULT 0,
    strength    INTEGER DEFAULT 0,
    check_note  TEXT DEFAULT '',
    found_at    TEXT DEFAULT '',
    last_checked_at TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS channels (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id    INTEGER NOT NULL REFERENCES people(id),
    kind         TEXT NOT NULL,
    value        TEXT NOT NULL,
    source_kind  TEXT DEFAULT '',
    source_url   TEXT DEFAULT '',
    is_valid     INTEGER DEFAULT 0,
    guessed      INTEGER DEFAULT 0,
    strength     INTEGER DEFAULT 0,
    check_note   TEXT DEFAULT '',
    found_at     TEXT DEFAULT '',
    last_checked_at TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS evidence (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id   INTEGER NOT NULL REFERENCES people(id),
    source_kind TEXT DEFAULT '',
    url         TEXT DEFAULT '',
    quote       TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS statuses (
    company_id INTEGER PRIMARY KEY REFERENCES companies(id),
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS arbiter_verdicts (
    company_id    INTEGER PRIMARY KEY REFERENCES companies(id),
    chosen_person TEXT DEFAULT '',
    role_fit      TEXT DEFAULT '',
    verdict       TEXT NOT NULL,
    confidence    REAL DEFAULT 0,
    reasoning     TEXT DEFAULT '',
    citations     TEXT DEFAULT '',
    best_channel  TEXT DEFAULT '',
    next_step     TEXT DEFAULT '',
    model         TEXT DEFAULT '',
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS channel_verdicts (
    kind       TEXT NOT NULL,
    value      TEXT NOT NULL,
    person_name TEXT DEFAULT '',
    company    TEXT DEFAULT '',
    verdict    TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (kind, value)
);

-- Журнал наблюдений: что и когда мы видели у компании.
--
-- Зачем отдельная таблица. `channels.found_at` отвечает только за один
-- канал одной карточки: он перезаписывается вместе с ней и не помнит, что
-- было в прошлом прогоне. А вопрос клиента звучит иначе — «когда у них
-- сменился закупщик». Для этого нужна история по компании целиком.
--
-- Строка здесь — не событие, а факт: «этот человек (или этот канал) есть
-- у компании, впервые замечен тогда-то, последний раз тогда-то». Повторный
-- прогон не добавляет строку, а сдвигает `last_seen`. Поэтому таблица не
-- растёт от числа прогонов и отвечает на вопрос одним запросом.
CREATE TABLE IF NOT EXISTS observations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    company_key TEXT NOT NULL,
    kind        TEXT NOT NULL,
    value       TEXT NOT NULL,
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL,
    run_id      INTEGER,
    UNIQUE (company_key, kind, value)
);

CREATE INDEX IF NOT EXISTS idx_observations_key ON observations(company_key);

-- Сохранённые выборки: «клининг Москва до 5 млн» в один клик.
-- Фильтры лежат JSON-строкой, а не колонками: набор фильтров меняется
-- быстрее, чем схема, и миграция на каждый новый фильтр тут не нужна.
CREATE TABLE IF NOT EXISTS saved_views (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    email      TEXT NOT NULL,
    name       TEXT NOT NULL,
    filters    TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (email, name)
);
CREATE TABLE IF NOT EXISTS imports (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    filename    TEXT DEFAULT '',
    file        TEXT DEFAULT '',
    mapping     TEXT DEFAULT '',
    rows        INTEGER DEFAULT 0,
    loaded      INTEGER DEFAULT 0,
    duplicates  INTEGER DEFAULT 0,
    errors      INTEGER DEFAULT 0,
    report_file TEXT DEFAULT '',
    created_at  TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_companies_run ON companies(run_id);
CREATE INDEX IF NOT EXISTS idx_people_company ON people(company_id);
CREATE INDEX IF NOT EXISTS idx_channels_person ON channels(person_id);
-- Выдача из базы ищет последний снимок по домену. Без индекса на lower(domain)
-- это полный перебор всех прогонов: на тысяче строк терпимо, на миллионе — нет.
CREATE INDEX IF NOT EXISTS idx_companies_domain ON companies(lower(domain));
CREATE INDEX IF NOT EXISTS idx_evidence_person ON evidence(person_id);
"""

STATUS_LABELS = {
    "new": "Новый",
    "queued": "В очереди",
    "contacted": "Написали",
    "replied": "Ответил",
    "meeting": "Встреча",
    "rejected": "Не подходит",
}


def _py_lower(value) -> str:
    """Нижний регистр средствами Python, а не SQLite.

    Встроенный `lower()` в SQLite понижает только латиницу. На кириллице он
    возвращает строку как есть, поэтому ключи «Ромашка» и «ромашка» не
    совпадали, и одна компания превращалась в две карточки.
    """
    return value.strip().lower() if isinstance(value, str) else ""


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.create_function("py_lower", 1, _py_lower, deterministic=True)
    # Без таймаута фоновый сбор и интерфейс ловят «database is locked»:
    # UI опрашивает прогон каждую секунду, пока идет запись.
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


SCHEMA_V2 = """
CREATE TABLE IF NOT EXISTS person_companies (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id   INTEGER NOT NULL REFERENCES people(id),
    company_id  INTEGER NOT NULL REFERENCES companies(id),
    role        TEXT DEFAULT '',
    link_type   TEXT DEFAULT 'works',
    date_from   TEXT DEFAULT '',
    date_to     TEXT DEFAULT '',
    source      TEXT DEFAULT '',
    confidence  REAL DEFAULT 0,
    actual      INTEGER DEFAULT 1,
    status      TEXT DEFAULT 'active',
    updated_at  TEXT DEFAULT '',
    UNIQUE(person_id, company_id, role)
);

CREATE TABLE IF NOT EXISTS contacts (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    kind             TEXT NOT NULL,
    raw_value        TEXT DEFAULT '',
    value            TEXT DEFAULT '',
    check_status     TEXT DEFAULT 'unchecked',
    ownership_status TEXT DEFAULT 'unknown',
    source_kind      TEXT DEFAULT '',
    source_url       TEXT DEFAULT '',
    first_seen       TEXT DEFAULT '',
    last_checked     TEXT DEFAULT '',
    note             TEXT DEFAULT '',
    conflict_note    TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_contacts_value ON contacts(kind, value);

CREATE TABLE IF NOT EXISTS contact_links (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    contact_id  INTEGER NOT NULL REFERENCES contacts(id),
    entity_type TEXT NOT NULL,
    entity_id   INTEGER NOT NULL,
    role        TEXT DEFAULT 'owner',
    confidence  REAL DEFAULT 0,
    UNIQUE(contact_id, entity_type, entity_id)
);

CREATE TABLE IF NOT EXISTS evidences (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type  TEXT NOT NULL,
    entity_id    INTEGER NOT NULL,
    fact         TEXT DEFAULT '',
    source_name  TEXT DEFAULT '',
    source_type  TEXT DEFAULT '',
    url          TEXT DEFAULT '',
    quote        TEXT DEFAULT '',
    context      TEXT DEFAULT '',
    method       TEXT DEFAULT '',
    match_basis  TEXT DEFAULT '',
    reliability  TEXT DEFAULT '',
    published_at TEXT DEFAULT '',
    received_at  TEXT DEFAULT '',
    checked_at   TEXT DEFAULT '',
    extra        TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_evidences_entity ON evidences(entity_type, entity_id);

CREATE TABLE IF NOT EXISTS sources (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT UNIQUE NOT NULL,
    kind       TEXT DEFAULT '',
    adapter    TEXT DEFAULT '',
    status     TEXT DEFAULT 'ok',
    note       TEXT DEFAULT '',
    limits     TEXT DEFAULT '',
    cost       TEXT DEFAULT '',
    calls      INTEGER DEFAULT 0,
    ok_calls   INTEGER DEFAULT 0,
    errors     INTEGER DEFAULT 0,
    total_ms   INTEGER DEFAULT 0,
    last_call  TEXT DEFAULT '',
    updated_at TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS company_finances (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id INTEGER NOT NULL REFERENCES companies(id),
    year       INTEGER NOT NULL,
    revenue    REAL,
    profit     REAL,
    source     TEXT DEFAULT '',
    url        TEXT DEFAULT '',
    note       TEXT DEFAULT '',
    created_at TEXT DEFAULT '',
    UNIQUE(company_id, year, source)
);

CREATE TABLE IF NOT EXISTS audit_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    email      TEXT DEFAULT '',
    action     TEXT NOT NULL,
    entity     TEXT DEFAULT '',
    entity_id  INTEGER,
    detail     TEXT DEFAULT '',
    created_at TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_audit_email ON audit_log(email, id DESC);

CREATE TABLE IF NOT EXISTS news_publications (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id   INTEGER NOT NULL REFERENCES companies(id),
    run_id       INTEGER,
    title        TEXT DEFAULT '',
    url          TEXT DEFAULT '',
    source       TEXT DEFAULT '',
    snippet      TEXT DEFAULT '',
    published_at TEXT DEFAULT '',
    found_at     TEXT DEFAULT '',
    event_type   TEXT DEFAULT '',
    relevance    REAL,
    analyzed     INTEGER DEFAULT 0,
    UNIQUE(company_id, url)
);

CREATE TABLE IF NOT EXISTS jobs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id       INTEGER,
    company_id   INTEGER,
    company_name TEXT DEFAULT '',
    company_key  TEXT DEFAULT '',
    stage        TEXT DEFAULT 'pending',
    step         TEXT DEFAULT '',
    attempts     INTEGER DEFAULT 0,
    max_attempts INTEGER DEFAULT 3,
    error        TEXT DEFAULT '',
    created_at   TEXT DEFAULT '',
    started_at   TEXT DEFAULT '',
    finished_at  TEXT DEFAULT '',
    worker       TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_jobs_run ON jobs(run_id);
CREATE INDEX IF NOT EXISTS idx_jobs_stage ON jobs(stage);
"""


def init_db() -> None:
    with connect() as conn:
        # WAL, а не delete: читатели не блокируют писателя. Прогон пишет
        # карточки, интерфейс в это же время читает прогресс.
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        conn.executescript(SCHEMA_V2)
        _ensure_columns(conn)
        _backfill_run_source(conn)
        _backfill_dates(conn)
        _fix_evidence_urls(conn)


_INTERRUPTED = "прогон прерван: процесс остановлен, не досчитав"


def recover_interrupted_runs() -> int:
    """Пометить прогоны, которые остались в running после падения процесса.

    Блокировка прогона живет в памяти процесса. Процесс упал или его
    перезапустили, блокировка исчезла, а строка в runs осталась running.
    Интерфейс в этом случае опрашивает прогон без конца: статус никогда не
    станет done, и человек видит вечный счетчик вместо результата.

    Вызывается на старте приложения: в свежем процессе ни один прогон идти
    не может, значит все running — наследие упавшего.
    """
    with connect() as conn:
        cur = conn.execute(
            "UPDATE runs SET status = 'error', finished_at = ?,"
            " note = CASE WHEN note = '' THEN ? ELSE note || '; ' || ? END"
            " WHERE status = 'running'",
            (_now(), _INTERRUPTED, _INTERRUPTED),
        )
        return cur.rowcount


def _fix_evidence_urls(conn: sqlite3.Connection) -> None:
    """Починить ссылки-доказательства, которые уже лежат в базе.

    Раньше ссылка на ЕГРЮЛ собиралась как `https://dadata.ru/<ИНН>`. Такого
    адреса у DaData нет, он отдает 404: доказательство выглядело проверяемым
    и не проверялось. Правка в коде не спасает старые строки, поэтому здесь
    они переписываются на официальный сервис ФНС. ИНН при этом не теряется:
    он записан в цитате доказательства.
    """
    fixed = conn.execute(
        "UPDATE evidence SET url = ?"
        " WHERE source_kind = 'egrul' AND url LIKE '%dadata.ru/%'",
        (EGRUL_SEARCH_URL,),
    ).rowcount
    if fixed:
        log.info("ссылки ЕГРЮЛ переписаны на сервис ФНС: %s", fixed)


def _backfill_dates(conn: sqlite3.Connection) -> None:
    """Проставить дату находки старым каналам по дате прогона.

    Точной даты у них нет, но прогон — это когда контакт действительно
    появился в базе. Пустая дата хуже приблизительной: она выключает и
    проверку срока жизни, и колонку «Проверено» в карточке.
    """
    stale = conn.execute(
        "SELECT COUNT(*) FROM channels WHERE found_at = ''"
    ).fetchone()[0]
    if stale:
        conn.execute(
            "UPDATE channels SET found_at = COALESCE(("
            "  SELECT r.created_at FROM people p JOIN companies c ON p.company_id = c.id"
            "  JOIN runs r ON c.run_id = r.id WHERE p.id = channels.person_id), '')"
            " WHERE found_at = ''"
        )
    stale = conn.execute(
        "SELECT COUNT(*) FROM company_channels WHERE found_at = ''"
    ).fetchone()[0]
    if stale:
        conn.execute(
            "UPDATE company_channels SET found_at = COALESCE(("
            "  SELECT r.created_at FROM companies c JOIN runs r ON c.run_id = r.id"
            "  WHERE c.id = company_channels.company_id), '')"
            " WHERE found_at = ''"
        )


def _ensure_columns(conn: sqlite3.Connection) -> None:
    """Досыпать колонки, появившиеся после первых прогонов.

    SQLite не умеет `ADD COLUMN IF NOT EXISTS`, а база на VPS уже с данными —
    пересоздавать её ради одной колонки нельзя.
    """
    additions = {
        # Источник прогона. Без него карточка прогона не знает, откуда пришли
        # компании, и интерфейс подсвечивает чип по умолчанию, а не тот,
        # которым пользовались. На демонстрации это путает.
        "runs": [("source", "TEXT DEFAULT ''"), ("owner", "TEXT DEFAULT ''")],
        "imports": [("owner", "TEXT DEFAULT ''")],
        "companies": [
            ("reuse_note", "TEXT DEFAULT ''"),
            # Поля карточки компании из ЕГРЮЛ. Раньше отрасль хранилась только
            # текстом ОКВЭД-описания, а города и региона не было вовсе: их
            # вытаскивали из адреса на каждом чтении. Отдельные колонки нужны,
            # чтобы по ним можно было фильтровать и считать, а не разбирать
            # строку заново в каждом запросе.
            # ОГРН — из модели «Компания» в ТЗ. Приходит из DaData вместе с
            # ИНН, но раньше не сохранялся: в карточке его не было вовсе.
            ("ogrn", "TEXT DEFAULT ''"),
            # Численность сотрудников. Бесплатный тариф DaData это поле не
            # отдаёт, платный «Расширенный» отдаёт. Колонка и запись готовы
            # заранее: когда появится ключ, наполнение пойдёт тем же
            # backfill-egrul.py без правки кода.
            ("employees", "INTEGER"),
            # Повод: тип и дата. Раньше тип угадывался по наличию извещения
            # на чтении, а дата вакансии не сохранялась вовсе.
            ("trigger_type", "TEXT DEFAULT ''"),
            ("trigger_date", "TEXT DEFAULT ''"),
            # Новость как повод: ссылка на публикацию и заголовок.
            ("trigger_url", "TEXT DEFAULT ''"),
            ("trigger_title", "TEXT DEFAULT ''"),
            # Маркер активности компании (hh): краткая сводка «что происходит».
            ("activity", "TEXT DEFAULT ''"),
            ("activity_date", "TEXT DEFAULT ''"),
            ("okved", "TEXT DEFAULT ''"),
            ("city", "TEXT DEFAULT ''"),
            ("region", "TEXT DEFAULT ''"),
            ("egrul_at", "TEXT DEFAULT ''"),
            # Повод. Раньше ниша, цена и срок жили только в data/tenders.json и
            # подклеивались на чтении по номеру из URL. Из-за этого фильтры по
            # цене и сроку были невозможны в принципе: в базе нечего было
            # отбирать. ТЗ требует нишу и город отдельными полями — это они.
            ("niche", "TEXT DEFAULT ''"),
            ("price", "REAL"),
            ("deadline", "TEXT DEFAULT ''"),
        ],
        "people": [
            # ТЗ, модель «Человек»: ФИО, должность, класс роли, источники,
            # дата первого появления. Даты не было — и вопрос «когда у них
            # сменился закупщик» не имел ответа даже в теории.
            ("first_seen", "TEXT DEFAULT ''"),
        ],
        "channels": [
            ("found_at", "TEXT DEFAULT ''"),
            ("last_checked_at", "TEXT DEFAULT ''"),
            ("source_value", "TEXT DEFAULT ''"),
        ],
        "company_channels": [
            ("found_at", "TEXT DEFAULT ''"),
            ("last_checked_at", "TEXT DEFAULT ''"),
            ("source_value", "TEXT DEFAULT ''"),
        ],
        "person_companies": [
            ("status", "TEXT DEFAULT 'active'"),
        ],
        "contacts": [
            ("conflict_note", "TEXT DEFAULT ''"),
        ],
    }
    for table, columns in additions.items():
        have = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, decl in columns:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


def _backfill_run_source(conn: sqlite3.Connection) -> None:
    """Заполнить источник у прогонов, сделанных до появления колонки.

    Итоговая строка прогона начинается с названия источника, поэтому источник
    восстанавливается по ней. Прогоны без узнаваемого итога остаются пустыми:
    угадывать источник хуже, чем не показывать его.
    """
    rows = conn.execute(
        "SELECT id, note FROM runs WHERE source IS NULL OR source = ''"
    ).fetchall()
    for row in rows:
        note = (row["note"] or "").strip().lower()
        if note.startswith("фнс") or note.startswith("реестр"):
            source = "msp"
        elif note.startswith("закупки"):
            source = "tenders"
        elif note.startswith("вакансии"):
            source = "hh"
        elif note.startswith("из базы"):
            source = "base"
        elif note.startswith("список"):
            source = "list"
        else:
            continue
        conn.execute("UPDATE runs SET source = ? WHERE id = ?", (source, row["id"]))


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def create_run(
    query: str, area: str, pages: int, min_strength: str, source: str = "",
    owner: str = "",
) -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO runs (query, area, pages, min_strength, source, owner, status, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, 'running', ?)",
            (query, area, pages, min_strength, source or "", owner or "", _now()),
        )
        return int(cur.lastrowid)


def finish_run(run_id: int, status: str, note: str = "") -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE runs SET status = ?, note = ?, finished_at = ?,"
            " companies_total = (SELECT COUNT(*) FROM companies WHERE run_id = ?),"
            " people_total = (SELECT COUNT(*) FROM people p JOIN companies c"
            "   ON p.company_id = c.id WHERE c.run_id = ?)"
            " WHERE id = ?",
            (status, note, _now(), run_id, run_id, run_id),
        )


def add_company(run_id: int, signal, profile, party=None, egrul_note: str = "",
                company_channels=None) -> int:
    """Компания = сигнал найма + профиль работодателя + юрлицо из ЕГРЮЛ."""
    roles = "; ".join(signal.roles[:5]) if signal.roles else ""
    # Повод пишется в карточку сразу, а не подклеивается из JSON на чтении:
    # иначе фильтры по нише, цене и сроку не работают, а карточка зависит от
    # того, на месте ли файл извещений.
    notice = getattr(signal, "notice", None)
    niche = (getattr(notice, "niche", "") or "")
    price = getattr(notice, "price", None)
    deadline = (getattr(notice, "deadline", "") or "")
    # Тип повода: закупка, вакансия или ничего (список, реестр). Дата повода —
    # дата публикации вакансии из hh; у закупки её в источнике нет, там есть
    # только дедлайн, и он лежит в отдельном поле.
    trigger_date = (getattr(signal, "published_at", "") or "")[:10]
    if notice is not None:
        trigger_type = "tender"
    elif getattr(signal, "sample_vacancy_url", "") or getattr(signal, "vacancies", 0):
        trigger_type = "hh"
    else:
        trigger_type = ""
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO companies (run_id, name, domain, industry, size, rating,"
            " rating_count, total_open, trigger_vacancies, trigger_share, strength,"
            " employer_id, site_url, vacancy_url, address, accredited_it, roles, profile_ok,"
            " inn, ogrn, employees, legal_name, legal_status, director_name, director_post,"
            " entity_confirmed, egrul_note, niche, price, deadline,"
            " trigger_type, trigger_date)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                run_id,
                (profile.name if profile and profile.name else signal.company),
                (profile.domain if profile else ""),
                ("; ".join(profile.industries[:2]) if profile else ""),
                (profile.size_category if profile else ""),
                (profile.rating if profile else None),
                (profile.rating_count if profile else None),
                signal.total_open,
                signal.vacancies,
                signal.trigger_share,
                signal.strength,
                signal.employer_id,
                (profile.site_url if profile else ""),
                signal.sample_vacancy_url,
                # У закупок профиля работодателя нет, но адрес заказчика есть в
                # извещении. Без него у компании не было ни региона, ни города.
                # У закупок адрес в извещении, у реестра МСП города в адресе
                # нет вовсе, есть только cityname. Без этого fallback карточка
                # из реестра оставалась без территории.
                # Порядок: адрес из ЕГРЮЛ, адрес профиля, адрес сигнала, город.
                # Адрес ЕГРЮЛ стоит первым, потому что он единственный полный:
                # «620036, Свердловская обл, г Екатеринбург, ул ...». Из него
                # разбирается и регион, и город.
                # Проверять только `profile` мало: у компании из реестра профиль
                # есть, но пустой, и город терялся.
                ((party.address if party else "")
                 or (profile.address if profile else "")
                 or getattr(signal, "address", "")
                 or getattr(signal, "area", "")),
                1 if (profile and profile.accredited_it) else 0,
                roles,
                1 if profile else 0,
                # ИНН из реестра МСП настоящий и приходит без ЕГРЮЛ. Терять его
                # нельзя: это единственный идентификатор компании в карточке.
                (party.inn if party else getattr(signal, "inn", "")),
                (party.ogrn if party else ""),
                (party.employee_count if party else None),
                (party.short_name or party.name) if party else "",
                (party.status if party else ""),
                (party.director_person if party else ""),
                (party.director_post if party else ""),
                1 if (party and party.confirmed_by_inn) else 0,
                egrul_note,
                niche,
                price,
                deadline,
                trigger_type,
                trigger_date,
            ),
        )
        company_id = int(cur.lastrowid)
        for channel in company_channels or []:
            conn.execute(
                "INSERT INTO company_channels (company_id, kind, value, source_kind,"
                " source_url, source_value, is_valid, strength, check_note, found_at, last_checked_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    company_id,
                    channel.kind,
                    channel.value,
                    channel.source_kind,
                    channel.source_url,
                    getattr(channel, "source_value", "") or "",
                    1 if channel.is_valid else 0,
                    channel.strength,
                    channel.check_note,
                    channel.found_at or _now(),
                    channel.last_checked_at or (_now() if channel.check_note else ""),
                ),
            )
            # Тот же контакт в самостоятельной сущности: один номер может быть
            # связан и с компанией, и с человеком.
            check_status = (
                "format_ok" if channel.is_valid
                else ("invalid" if channel.check_note else "unchecked")
            )
            ownership = (
                "confirmed" if (channel.is_valid and not channel.guessed) else "unknown"
            )
            add_contact(
                conn, channel.kind, channel.value, channel.value,
                check_status=check_status, ownership_status=ownership,
                source_kind=channel.source_kind, source_url=channel.source_url,
                note=channel.check_note or "",
                entity_type="company", entity_id=company_id, role="company",
            )
            add_evidence(
                conn, "company", company_id, fact="company_channel",
                source_name=channel.source_kind or "website",
                source_type=channel.source_kind or "website",
                url=channel.source_url or "",
                quote=f"{channel.kind}: {channel.value}",
                method="pipeline",
                match_basis="company_site" if channel.source_url else (channel.source_kind or ""),
                reliability="confirmed" if channel.is_valid else "probable",
            )
        if party and party.inn:
            add_evidence(
                conn, "company", company_id, fact="legal_entity",
                source_name="dadata" if party.confirmed_by_inn else "egrul",
                source_type="registry",
                url=f"https://egrul.nalog.ru/?inn={party.inn}",
                quote=f"{party.short_name or party.name} (ИНН {party.inn}, ОГРН {party.ogrn or '-'})",
                context=f"Руководитель: {party.director_person or '-'} ({party.director_post or '-'})",
                method="inn_lookup",
                match_basis="inn",
                reliability="confirmed" if party.confirmed_by_inn else "probable",
            )
        if signal.sample_vacancy_url or trigger_type:
            add_evidence(
                conn, "company", company_id, fact="trigger",
                source_name=getattr(signal, "source", "") or trigger_type or "signal",
                source_type="trigger",
                url=signal.sample_vacancy_url or "",
                quote=f"{trigger_type or 'повод'}: {signal.company}",
                method="signal_extract",
                match_basis="company",
                reliability="confirmed" if signal.sample_vacancy_url else "probable",
                published_at=trigger_date or "",
            )
        # Каналы компании попадают в журнал сразу, тем же соединением.
        # Люди добавляются отдельным вызовом из `add_person`: на момент
        # сохранения компании их ещё нет.
        note_observations(company_id, conn)
        return company_id


def add_person(company_id: int, person, resolution) -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO people (company_id, full_name, role, role_class, score,"
            " verdict, sources_agree, reasons, first_seen)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (
                company_id,
                person.full_name,
                person.role,
                person.role_class,
                round(resolution.score, 3),
                resolution.verdict,
                resolution.sources_agree,
                "; ".join(resolution.reasons),
                _now(),
            ),
        )
        person_id = int(cur.lastrowid)

        for channel in person.channels:
            conn.execute(
                "INSERT INTO channels (person_id, kind, value, source_kind, source_url,"
                " source_value, is_valid, guessed, strength, check_note, found_at, last_checked_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    person_id,
                    channel.kind,
                    channel.value,
                    channel.source_kind,
                    channel.source_url,
                    getattr(channel, "source_value", "") or "",
                    1 if channel.is_valid else 0,
                    1 if channel.guessed else 0,
                    channel.strength,
                    channel.check_note,
                    channel.found_at or _now(),
                    channel.last_checked_at or (_now() if channel.check_note else ""),
                ),
            )

        for item in person.evidence:
            conn.execute(
                "INSERT INTO evidence (person_id, source_kind, url, quote)"
                " VALUES (?,?,?,?)",
                (person_id, item.source_kind, item.url, item.quote),
            )

        # Модель ТЗ: связь человек↔компания (многие-ко-многим), самостоятельные
        # контакты и доказательства с методом и основанием сопоставления.
        link_person_company(conn, person_id, company_id, role=person.role or "",
                            link_type="works", source="pipeline",
                            confidence=float(resolution.score or 0), actual=1)
        for channel in person.channels:
            check_status = (
                "format_ok" if channel.is_valid
                else ("invalid" if channel.check_note else "unchecked")
            )
            ownership = (
                "unconfirmed" if channel.guessed
                else ("confirmed" if channel.is_valid else "unknown")
            )
            add_contact(
                conn, channel.kind, channel.value, channel.value,
                check_status=check_status, ownership_status=ownership,
                source_kind=channel.source_kind, source_url=channel.source_url,
                note=channel.check_note or "",
                entity_type="person", entity_id=person_id,
                role="possible" if channel.guessed else "owner",
            )
        for item in person.evidence:
            add_evidence(
                conn, "person", person_id, fact="channel",
                source_name=item.source_kind, source_type=item.source_kind,
                url=item.url, quote=item.quote, method="pipeline",
            )
        # Человек и его каналы — в журнал наблюдений. Именно эта строка
        # отвечает на вопрос «когда появился закупщик и когда он сменился».
        note_observations(company_id, conn)
        return person_id


def note_observations(company_id: int, conn: sqlite3.Connection | None = None) -> int:
    """Отметить в журнале, что мы сегодня видели у компании.

    Вызывается после сохранения карточки, а не во время: журнал описывает
    итог, а не процесс. Повторный прогон не плодит строки — у существующей
    пары «компания + контакт» сдвигается `last_seen`, поэтому по таблице
    видно и когда контакт появился, и жив ли он сейчас.

    Ключ компании считается тем же выражением, что и дедупликация в выдаче:
    ИНН, потом домен, потом название. Если бы ключи расходились, журнал
    показывал бы историю не той компании.

    `conn` передаётся снаружи, когда вызов идёт внутри уже открытой
    транзакции. Второе соединение к тому же файлу в этот момент встанет
    в «database is locked» и уронит сохранение карточки.
    """
    if conn is not None:
        return _note_observations(conn, company_id)
    with connect() as own:
        return _note_observations(own, company_id)


def _note_observations(conn: sqlite3.Connection, company_id: int) -> int:
    now = _now()
    key = _base_key("c")
    run_row = conn.execute(
        "SELECT run_id FROM companies WHERE id = ?", (company_id,)
    ).fetchone()
    run_id = int(run_row["run_id"]) if run_row else 0

    touched = 0
    # Три источника строк: человек, его личные каналы и каналы компании.
    # Даты подставляются параметрами, а не выражением: `first_seen` и
    # `last_seen` при первом появлении совпадают.
    sources = (
        "SELECT {key}, 'person', p.full_name, ?, ?, ? FROM companies c"
        " JOIN people p ON p.company_id = c.id"
        " WHERE c.id = ? AND coalesce(p.full_name,'') <> ''",
        # Гипотезы по шаблону в журнал не идут: `ivan.petrov@` — это не
        # контакт, а обещание его найти. Иначе история компании заполняется
        # шестью догадками и настоящий канал в ней теряется.
        "SELECT {key}, 'person_channel', ch.kind || ':' || ch.value, ?, ?, ?"
        " FROM companies c JOIN people p ON p.company_id = c.id"
        " JOIN channels ch ON ch.person_id = p.id"
        " WHERE c.id = ? AND coalesce(ch.value,'') <> '' AND ch.guessed = 0",
        "SELECT {key}, 'company_channel', cc.kind || ':' || cc.value, ?, ?, ?"
        " FROM companies c JOIN company_channels cc ON cc.company_id = c.id"
        " WHERE c.id = ? AND coalesce(cc.value,'') <> ''",
    )
    for template in sources:
        cur = conn.execute(
            "INSERT INTO observations"
            " (company_key, kind, value, first_seen, last_seen, run_id)"
            " " + template.format(key=key) +
            " ON CONFLICT(company_key, kind, value) DO UPDATE SET"
            "   first_seen = min(observations.first_seen, excluded.first_seen),"
            "   last_seen = max(observations.last_seen, excluded.last_seen),"
            "   run_id = excluded.run_id",
            (now, now, run_id, company_id),
        )
        touched += max(cur.rowcount, 0)
    return touched


def save_view(email: str, name: str, filters: dict) -> int:
    """Сохранить набор фильтров под именем. Одно имя — одна выборка."""
    email = (email or "").strip().lower()
    name = (name or "").strip()
    if not email or not name:
        raise ValueError("нужны почта и название выборки")
    payload = json.dumps(filters or {}, ensure_ascii=False)
    with connect() as conn:
        conn.execute(
            "INSERT INTO saved_views (email, name, filters, created_at)"
            " VALUES (?,?,?,datetime('now'))"
            " ON CONFLICT(email, name) DO UPDATE SET"
            "   filters = excluded.filters, created_at = excluded.created_at",
            (email, name, payload),
        )
        row = conn.execute(
            "SELECT id FROM saved_views WHERE email = ? AND name = ?", (email, name)
        ).fetchone()
    return int(row["id"]) if row else 0


def list_views(email: str) -> list[dict]:
    email = (email or "").strip().lower()
    with connect() as conn:
        rows = conn.execute(
            "SELECT id, name, filters, created_at FROM saved_views"
            " WHERE email = ? ORDER BY created_at DESC, id DESC",
            (email,),
        ).fetchall()
    out = []
    for row in rows:
        try:
            filters = json.loads(row["filters"] or "{}")
        except (TypeError, ValueError):
            filters = {}
        out.append({
            "id": row["id"],
            "name": row["name"],
            "filters": filters,
            "created_at": row["created_at"],
        })
    return out


def add_import(filename: str, file: str, mapping: dict, rows: int, loaded: int,
               duplicates: int, errors: int, report_file: str, owner: str = "") -> int:
    """Записать историю импорта исходной базы."""
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO imports (filename, file, mapping, rows, loaded, duplicates, errors,"
            " report_file, owner, created_at) VALUES (?,?,?,?,?,?,?,?,?,datetime('now'))",
            (filename, file, json.dumps(mapping, ensure_ascii=False), rows, loaded,
             duplicates, errors, report_file, owner or ""),
        )
        return int(cur.lastrowid)


def list_imports(limit: int = 20, email: str = "") -> list[dict]:
    with connect() as conn:
        if email:
            rows = conn.execute(
                "SELECT * FROM imports WHERE owner = ? OR owner = '' ORDER BY id DESC LIMIT ?",
                (email, limit),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM imports ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(row) for row in rows]


def get_import(import_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM imports WHERE id = ?", (int(import_id),)).fetchone()
    return dict(row) if row else None


def existing_company_keys(owner: str = '') -> set[str]:
    """Ключи уже известных компаний: ИНН, домен или нормализованное название.

    По ним импорт отсеивает дубли: повторная загрузка того же файла не должна
    плодить компании.
    """
    import re as _re

    keys: set[str] = set()
    where = " WHERE r.owner = ? OR r.owner = ''" if owner else ""
    params = (owner,) if owner else ()
    with connect() as conn:
        for row in conn.execute(
            "SELECT c.inn, c.domain, c.name FROM companies c JOIN runs r ON c.run_id = r.id" + where,
            params,
        ):
            inn = _re.sub(r"\D", "", row["inn"] or "")
            if inn:
                keys.add("inn:" + inn)
            dom = (row["domain"] or "").strip().lower()
            if dom:
                keys.add("site:" + dom)
            nm = _re.sub(r"[^a-zа-я0-9]+", "", (row["name"] or "").lower())
            if nm:
                keys.add("name:" + nm)
    return keys


def delete_view(email: str, view_id: int) -> bool:
    email = (email or "").strip().lower()
    with connect() as conn:
        cur = conn.execute(
            "DELETE FROM saved_views WHERE email = ? AND id = ?", (email, int(view_id))
        )
    return bool(cur.rowcount)


def company_observations(company_id: int) -> list[dict]:
    """История компании: что и когда впервые увидели, когда видели в последний раз."""
    key = _base_key("c")
    with connect() as conn:
        rows = conn.execute(
            "SELECT o.kind, o.value, o.first_seen, o.last_seen FROM observations o"
            f" WHERE o.company_key = (SELECT {key} FROM companies c WHERE c.id = ?)"
            " ORDER BY o.first_seen ASC, o.value ASC",
            (company_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def list_runs(email: str = "") -> list[dict]:
    """Прогоны пользователя. Владелец '' — наследие до изоляции, видно всем."""
    with connect() as conn:
        if email:
            rows = conn.execute(
                "SELECT * FROM runs WHERE owner = ? OR owner = '' ORDER BY id DESC", (email,)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM runs ORDER BY id DESC").fetchall()
    return [dict(r) for r in rows]


def run_visible(run_id: int, email: str = "") -> bool:
    """Можно ли пользователю видеть прогон: свой или без владельца."""
    if not email:
        return True
    with connect() as conn:
        row = conn.execute("SELECT owner FROM runs WHERE id = ?", (int(run_id),)).fetchone()
    if row is None:
        return False
    return (row["owner"] or "") in ("", email)


def company_run_owner(company_id: int) -> str:
    with connect() as conn:
        row = conn.execute(
            "SELECT r.owner FROM companies c JOIN runs r ON r.id = c.run_id WHERE c.id = ?",
            (int(company_id),),
        ).fetchone()
    return (row["owner"] or "") if row else ""


def get_run(run_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    return dict(row) if row else None


def latest_run_id(email: str = "") -> int | None:
    with connect() as conn:
        if email:
            row = conn.execute(
                "SELECT id FROM runs WHERE owner = ? OR owner = '' ORDER BY id DESC LIMIT 1",
                (email,),
            ).fetchone()
        else:
            row = conn.execute("SELECT id FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    return int(row["id"]) if row else None


LEAD_SQL = """
SELECT
    c.id, c.name, c.domain, c.industry, c.size, c.rating, c.rating_count,
    c.total_open, c.trigger_vacancies, c.trigger_share, c.strength,
    c.employer_id, c.site_url, c.vacancy_url, c.address, c.accredited_it,
    c.roles, c.profile_ok,
    c.inn, c.ogrn, c.employees, c.legal_name, c.legal_status, c.director_name, c.director_post,
    c.entity_confirmed, c.egrul_note, c.reuse_note,
    -- Повод и территория: по этим полям работают фильтры ниши, города,
    -- цены и срока подачи. Без них строка неполная, и фильтровать нечего.
    c.niche, c.price, c.deadline, c.city, c.region, c.okved,
    c.trigger_type, c.trigger_date, c.trigger_url, c.trigger_title,
    c.activity, c.activity_date,
    p.id            AS person_id,
    p.full_name     AS person,
    p.role          AS role,
    p.role_class    AS role_class,
    p.score         AS score,
    p.verdict       AS verdict,
    p.sources_agree AS sources_agree,
    p.reasons       AS reasons,
    (SELECT COUNT(*) FROM channels ch WHERE ch.person_id = p.id)                AS channels_total,
    (SELECT COUNT(*) FROM channels ch WHERE ch.person_id = p.id AND ch.is_valid = 1
        AND ch.guessed = 0)                                                     AS channels_valid,
    (SELECT COUNT(*) FROM channels ch WHERE ch.person_id = p.id AND ch.is_valid = 1
        AND ch.guessed = 1)                                                     AS channels_guess,
    (SELECT ch.kind FROM channels ch WHERE ch.person_id = p.id AND ch.is_valid = 1
        ORDER BY CASE ch.kind WHEN 'telegram' THEN 0 ELSE 1 END LIMIT 1)         AS best_kind,
    (SELECT ch.value FROM channels ch WHERE ch.person_id = p.id AND ch.is_valid = 1
        ORDER BY CASE ch.kind WHEN 'telegram' THEN 0 ELSE 1 END LIMIT 1)         AS best_value,
    (SELECT s.value FROM statuses s WHERE s.company_id = c.id)                   AS status,
    (SELECT cc.value FROM company_channels cc WHERE cc.company_id = c.id
        AND cc.kind = 'telegram'
        ORDER BY cc.is_valid DESC, cc.strength DESC, cc.id ASC LIMIT 1)           AS company_tg,
    (SELECT cc.value FROM company_channels cc WHERE cc.company_id = c.id
        AND cc.kind = 'email'
        ORDER BY cc.is_valid DESC, cc.strength DESC, cc.id ASC LIMIT 1)           AS company_mail,
    -- Телефон сюда не входит: у него своя колонка в строке. Иначе один и тот
    -- же номер показывался дважды, во второй раз как «соцсеть компании».
    (SELECT cc.kind FROM company_channels cc WHERE cc.company_id = c.id
        AND cc.kind NOT IN ('telegram', 'email', 'phone')
        ORDER BY cc.is_valid DESC, cc.strength DESC, cc.id ASC LIMIT 1)           AS company_social_kind,
    (SELECT cc.value FROM company_channels cc WHERE cc.company_id = c.id
        AND cc.kind NOT IN ('telegram', 'email', 'phone')
        ORDER BY cc.is_valid DESC, cc.strength DESC, cc.id ASC LIMIT 1)           AS company_social,
    (SELECT COUNT(*) FROM company_channels cc WHERE cc.company_id = c.id)         AS company_channels_total,
    (SELECT a.verdict FROM arbiter_verdicts a WHERE a.company_id = c.id)          AS arbiter_verdict,
    (SELECT a.confidence FROM arbiter_verdicts a WHERE a.company_id = c.id)       AS arbiter_confidence,
    (SELECT a.chosen_person FROM arbiter_verdicts a WHERE a.company_id = c.id)    AS arbiter_person,
    (SELECT COUNT(*) FROM evidence e WHERE e.person_id = p.id
        AND e.source_kind = 'egrul')                                             AS egrul_evidence
FROM companies c
LEFT JOIN people p ON p.company_id = c.id
    AND p.id = (SELECT id FROM people WHERE company_id = c.id
                ORDER BY score DESC, id ASC LIMIT 1)
WHERE c.run_id = ?
ORDER BY
    CASE c.strength WHEN 'hot' THEN 0 WHEN 'warm' THEN 1 WHEN 'unverified' THEN 2
         WHEN 'weak' THEN 3 WHEN 'micro' THEN 4 WHEN 'enterprise' THEN 5 ELSE 6 END,
    c.trigger_vacancies DESC,
    c.total_open DESC
"""


def list_leads(run_id: int) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(LEAD_SQL, (run_id,)).fetchall()
        result = [dict(row) for row in rows]
        person_ids = [row["person_id"] for row in result if row["person_id"]]
        company_ids = [row["id"] for row in result]
        # Ручные решения применяются здесь, а не только при записи: иначе
        # снятый канал возвращался бы при каждом открытии прогона.
        verdicts = _verdicts_from(conn)

        by_person: dict[int, list] = {}
        if person_ids:
            marks = ",".join("?" * len(person_ids))
            channels = conn.execute(
                f"SELECT * FROM channels WHERE person_id IN ({marks})", person_ids
            ).fetchall()
            for channel in channels:
                item = _verdict_channel(channel, verdicts, "person")
                if item is None:
                    continue
                by_person.setdefault(channel["person_id"], []).append(item)

        by_company: dict[int, list] = {}
        if company_ids:
            marks = ",".join("?" * len(company_ids))
            company_channels = conn.execute(
                f"SELECT * FROM company_channels WHERE company_id IN ({marks})",
                company_ids,
            ).fetchall()
            for channel in company_channels:
                item = _verdict_channel(channel, verdicts, "company")
                if item is None:
                    continue
                by_company.setdefault(channel["company_id"], []).append(item)

    # Счётчики каналов в LEAD_SQL посчитаны по строкам базы, без оглядки на
    # решения. После фильтрации они врут, поэтому пересчитываем их из того же
    # списка, который уходит в интерфейс.
    if verdicts:
        for row in result:
            personal = by_person.get(row["person_id"] or 0, [])
            valid = [c for c in personal if c.get("is_valid")]
            row["channels_total"] = len(personal)
            row["channels_valid"] = sum(1 for c in valid if not c.get("guessed"))
            row["channels_guess"] = sum(1 for c in valid if c.get("guessed"))
            preferred = sorted(
                valid, key=lambda c: 0 if (c.get("kind") or "") == "telegram" else 1
            )
            row["best_kind"] = preferred[0]["kind"] if preferred else None
            row["best_value"] = preferred[0]["value"] if preferred else None

    # Температура считается по тем же правилам, что в карточке и выгрузке:
    # одна формула на три экрана, иначе «горячий» в списке и «тёплый»
    # в карточке — это два разных продукта.
    #
    # Каналы компании берутся из базы как есть, а не собираются из колонок
    # LEAD_SQL: там лежат только значения, без силы проверки, и синтетическая
    # «сила 2» делала тёплыми все компании подряд.
    for row in result:
        personal = by_person.get(row["person_id"] or 0, [])
        company_channels = by_company.get(row["id"], [])
        people = [{
            "role_class": row.get("role_class") or "",
            "channels": personal,
        }] if row["person_id"] else []
        row.update(tier_mod.classify(people, company_channels))
        # Каналы человека и компании — для карточек в интерфейсе: без них
        # карточка знала только best_kind/best_value и показывала «каналов нет».
        row["channels"] = [
            {"kind": c.get("kind") or "", "value": c.get("value") or "",
             "status": c.get("status") or "", "guessed": bool(c.get("guessed"))}
            for c in personal if c.get("status") != "rejected"
        ]
        row["company_channels"] = [
            {"kind": c.get("kind") or "", "value": c.get("value") or "",
             "status": c.get("status") or "", "guessed": bool(c.get("guessed"))}
            for c in company_channels if c.get("status") != "rejected"
        ][:6]
        # Сам номер в строке списка. Без него в таблице стоял «телефона нет»
        # у компании, у которой номер есть: владелец номера считался, а
        # значение не выбиралось вовсе.
        phone, owner = _best_phone(people, company_channels)
        row["phone"] = phone
        row["phone_pretty"] = phones.pretty(phone) if phone else ""
        row["phone_owner"] = owner or row.get("phone_owner") or ""

    # Порядок строк. В SQL приоритета нет: он считается здесь же, из каналов.
    # Без этой сортировки таблица выходила в порядке вставки, и у закупок, где
    # сигналов найма нет вовсе, первая строка была случайной. Сортировка
    # устойчивая, поэтому внутри равного приоритета остается порядок из SQL.
    result.sort(
        key=lambda row: (
            row.get("tier_order", 9),
            -(row.get("priority") or 0),
            -(row.get("trigger_vacancies") or 0),
            -(row.get("total_open") or 0),
        )
    )
    return result


def _best_phone(people: list[dict], company_channels: list[dict]) -> tuple[str, str]:
    """Лучший номер карточки и его владелец.

    Сначала мобильный человека, потом рабочий, потом номер компании. Обратный
    порядок означал бы, что у компании с общим номером и найденным ЛПР в
    карточке виден reception, и продавец звонит не тому, к кому шел.

    Владельца решает `phones.owner`, а не этот цикл: городской номер рядом с
    ФИО — рабочий номер отдела, а не личный канал. Раньше здесь возвращалось
    «личный» на любой номер человека, и в выгрузку уходило «личный» у приёмной.
    """
    fallback = ""
    for person in people:
        for channel in person.get("channels") or []:
            if channel.get("kind") != "phone":
                continue
            if channel.get("status") == "rejected" or channel.get("guessed"):
                continue
            value = channel.get("value") or ""
            kind = phones.owner(value, "person")
            if kind == phones.OWNER_PERSONAL:
                return value, kind
            if not fallback:
                fallback = value
    if fallback:
        return fallback, phones.owner(fallback, "person")
    for channel in company_channels:
        if channel.get("kind") == "phone" and channel.get("status") != "rejected":
            value = channel.get("value") or ""
            return value, phones.owner(value, "company")
    return "", ""


def _contacts_meta(conn: sqlite3.Connection, pairs: list[tuple[str, str]]) -> dict[tuple[str, str], dict]:
    if not pairs:
        return {}
    out: dict[tuple[str, str], dict] = {}
    for kind, value in set(pairs):
        if not kind or not value:
            continue
        row = conn.execute(
            "SELECT check_status, ownership_status, conflict_note"
            " FROM contacts WHERE kind = ? AND value = ?",
            (kind, value),
        ).fetchone()
        if row:
            out[(kind, value)] = dict(row)
    return out


def get_lead(company_id: int) -> dict | None:
    with connect() as conn:
        company = conn.execute(
            "SELECT * FROM companies WHERE id = ?", (company_id,)
        ).fetchone()
        if not company:
            return None
        people = conn.execute(
            "SELECT * FROM people WHERE company_id = ? ORDER BY score DESC",
            (company_id,),
        ).fetchall()
        pc_rows = conn.execute(
            "SELECT person_id, status, actual, source FROM person_companies WHERE company_id = ?",
            (company_id,),
        ).fetchall()
        pc_by_person: dict[int, dict] = {int(r["person_id"]): dict(r) for r in pc_rows}
        all_channels_by_person: dict[int, list] = {}
        all_pairs: list[tuple[str, str]] = []
        for person in people:
            ch_rows = conn.execute(
                "SELECT * FROM channels WHERE person_id = ?"
                " ORDER BY is_valid DESC, strength DESC",
                (person["id"],),
            ).fetchall()
            all_channels_by_person[int(person["id"])] = ch_rows
            for c in ch_rows:
                all_pairs.append((c["kind"], c["value"]))
        company_channels = conn.execute(
            "SELECT * FROM company_channels WHERE company_id = ?"
            " ORDER BY is_valid DESC, strength DESC, id ASC",
            (company_id,),
        ).fetchall()
        for c in company_channels:
            all_pairs.append((c["kind"], c["value"]))
        meta_map = _contacts_meta(conn, all_pairs)
        result_people = []
        for person in people:
            channels = all_channels_by_person.get(int(person["id"]), [])
            evidence = conn.execute(
                "SELECT * FROM evidence WHERE person_id = ?", (person["id"],)
            ).fetchall()
            item = dict(person)
            pc = pc_by_person.get(int(person["id"])) or {}
            link_st = pc.get("status") or ("active" if pc.get("actual", 1) else "stale")
            item["link_status"] = link_st
            item["link_status_label"] = contact_status.LINK_STATUS_LABELS.get(link_st, link_st)
            item["channels"] = [
                _decorate(c, "person", meta_map.get((c["kind"], c["value"])))
                for c in sorted(
                    channels,
                    key=lambda c: (
                        contact_status_order(c["kind"]),
                        -int(c["strength"] or 0),
                    ),
                )
            ]
            item["evidence"] = [dict(e) for e in evidence]
            result_people.append(item)
        status = conn.execute(
            "SELECT value FROM statuses WHERE company_id = ?", (company_id,)
        ).fetchone()
        company_evidences = conn.execute(
            "SELECT * FROM evidences WHERE entity_type = 'company' AND entity_id = ?"
            " ORDER BY id DESC",
            (company_id,),
        ).fetchall()
    data = dict(company)
    data["people"] = result_people
    data["company_channels"] = [
        _decorate(c, "company", meta_map.get((c["kind"], c["value"])))
        for c in sorted(
            company_channels,
            key=lambda c: (contact_status_order(c["kind"]), -int(c["strength"] or 0)),
        )
    ]
    data["company_evidences"] = [dict(e) for e in company_evidences]
    data.update(tier_mod.classify(result_people, data["company_channels"]))
    # Телефон отдельным полем карточки: это первое, что нужно продавцу, и
    # единственное, без чего лид не работает. Личный номер важнее общего,
    # но чей именно — подписано рядом.
    phone, phone_owner = _best_phone(result_people, data["company_channels"])
    data["phone"] = phone
    data["phone_pretty"] = phones.pretty(phone) if phone else ""
    data["phone_ready"] = bool(phone)
    if phone_owner:
        data["phone_owner"] = phone_owner
    data["arbiter"] = get_arbiter(company_id)
    data["status"] = status["value"] if status else "new"
    # История по компании, а не по этому снимку: когда впервые увидели
    # человека, когда — каждый канал, и живы ли они сейчас.
    data["observations"] = company_observations(company_id)
    data["finances"] = list_finances(company_id)
    return data


def save_arbiter(company_id: int, verdict: dict, model: str = "") -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO arbiter_verdicts (company_id, chosen_person, role_fit, verdict,"
            " confidence, reasoning, citations, best_channel, next_step, model, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(company_id) DO UPDATE SET"
            " chosen_person = excluded.chosen_person, role_fit = excluded.role_fit,"
            " verdict = excluded.verdict, confidence = excluded.confidence,"
            " reasoning = excluded.reasoning, citations = excluded.citations,"
            " best_channel = excluded.best_channel, next_step = excluded.next_step,"
            " model = excluded.model, created_at = excluded.created_at",
            (
                company_id,
                verdict.get("chosen_person") or "",
                verdict.get("role_fit") or "",
                verdict.get("verdict") or "unknown",
                float(verdict.get("confidence") or 0),
                verdict.get("reasoning") or "",
                json.dumps(verdict.get("citations") or [], ensure_ascii=False),
                verdict.get("best_channel") or "",
                verdict.get("next_step") or "",
                model,
                _now(),
            ),
        )


def get_arbiter(company_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM arbiter_verdicts WHERE company_id = ?", (company_id,)
        ).fetchone()
    if not row:
        return None
    data = dict(row)
    try:
        data["citations"] = json.loads(data.get("citations") or "[]")
    except json.JSONDecodeError:
        data["citations"] = []
    return data


def set_status(company_id: int, value: str) -> None:
    if value not in STATUS_LABELS:
        raise ValueError(f"неизвестный статус: {value}")
    with connect() as conn:
        conn.execute(
            "INSERT INTO statuses (company_id, value, updated_at) VALUES (?,?,?)"
            " ON CONFLICT(company_id) DO UPDATE SET value = excluded.value,"
            " updated_at = excluded.updated_at",
            (company_id, value, _now()),
        )


def stats(run_id: int) -> dict:
    with connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS companies,"
            " SUM(CASE WHEN domain <> '' THEN 1 ELSE 0 END) AS with_domain,"
            " SUM(CASE WHEN entity_confirmed = 1 THEN 1 ELSE 0 END) AS entity_confirmed,"
            " SUM(CASE WHEN director_name <> '' THEN 1 ELSE 0 END) AS with_director,"
            " SUM(trigger_vacancies) AS trigger_total"
            " FROM companies WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        people = conn.execute(
            "SELECT COUNT(*) AS people,"
            " SUM(CASE WHEN p.verdict = 'yes' THEN 1 ELSE 0 END) AS confirmed_leads"
            " FROM people p JOIN companies c"
            " ON p.company_id = c.id WHERE c.run_id = ?",
            (run_id,),
        ).fetchone()
        channels = conn.execute(
            "SELECT"
            # strength >= 2 — проверка ответила «да». Раньше здесь стояло
            # `is_valid = 1`, и в «подтверждённые» попадали каналы, где
            # совпало только ФИО: цифра выглядела вдвое лучше правды.
            " SUM(CASE WHEN ch.is_valid = 1 AND ch.guessed = 0 AND ch.strength >= 2"
            "   THEN 1 ELSE 0 END) AS confirmed,"
            " SUM(CASE WHEN ch.is_valid = 1 AND ch.guessed = 0 AND ch.strength = 1"
            "   THEN 1 ELSE 0 END) AS probable,"
            " SUM(CASE WHEN ch.is_valid = 1 AND ch.guessed = 1 THEN 1 ELSE 0 END) AS guessed"
            " FROM channels ch JOIN people p ON ch.person_id = p.id"
            " JOIN companies c ON p.company_id = c.id WHERE c.run_id = ?",
            (run_id,),
        ).fetchone()
        company_tg = conn.execute(
            "SELECT"
            " COUNT(DISTINCT CASE WHEN cc.kind = 'telegram' THEN cc.company_id END) AS tg,"
            " COUNT(DISTINCT CASE WHEN cc.kind = 'email' THEN cc.company_id END) AS mail,"
            " COUNT(DISTINCT CASE WHEN cc.kind = 'phone' THEN cc.company_id END) AS phone,"
            " COUNT(DISTINCT CASE WHEN cc.kind NOT IN ('telegram','email','phone')"
            "   THEN cc.company_id END) AS social"
            " FROM company_channels cc JOIN companies c ON cc.company_id = c.id"
            " WHERE c.run_id = ?",
            (run_id,),
        ).fetchone()
        marked = conn.execute(
            "SELECT SUM(CASE WHEN verdict = 'yes' THEN 1 ELSE 0 END) AS yes,"
            " SUM(CASE WHEN verdict = 'no' THEN 1 ELSE 0 END) AS no"
            " FROM channel_verdicts"
        ).fetchone()
    return {
        "companies": row["companies"] or 0,
        "with_domain": row["with_domain"] or 0,
        "entity_confirmed": row["entity_confirmed"] or 0,
        "with_director": row["with_director"] or 0,
        "trigger_total": row["trigger_total"] or 0,
        "people": people["people"] or 0,
        "confirmed_leads": people["confirmed_leads"] or 0,
        "channels_confirmed": channels["confirmed"] or 0,
        "channels_probable": channels["probable"] or 0,
        "channels_guessed": channels["guessed"] or 0,
        "company_tg": company_tg["tg"] or 0,
        "company_mail": company_tg["mail"] or 0,
        "company_phone": company_tg["phone"] or 0,
        "company_social": company_tg["social"] or 0,
        "marked_yes": marked["yes"] or 0,
        "marked_no": marked["no"] or 0,
    }


def save_verdict(kind: str, value: str, verdict: str, person_name: str = "",
                 company: str = "") -> None:
    """Запомнить ручное решение по каналу. Повторное решение перезаписывает."""
    if verdict not in ("yes", "no"):
        raise ValueError(f"неизвестное решение: {verdict}")
    with connect() as conn:
        conn.execute(
            "INSERT INTO channel_verdicts (kind, value, person_name, company, verdict, created_at)"
            " VALUES (?,?,?,?,?,?)"
            " ON CONFLICT(kind, value) DO UPDATE SET"
            " verdict = excluded.verdict,"
            " person_name = excluded.person_name,"
            " company = excluded.company,"
            " created_at = excluded.created_at",
            (
                (kind or "").strip().lower(),
                # Значение приводится к нижнему регистру уже при записи: иначе
                # `@Sergey_Shulyak` и `@sergey_shulyak` легли бы двумя строками,
                # и PRIMARY KEY перестал бы защищать от двойного решения.
                (value or "").strip().lstrip("@").lower(),
                person_name,
                company,
                verdict,
                datetime.now().isoformat(timespec="seconds"),
            ),
        )


def get_verdicts() -> dict[tuple[str, str], str]:
    """Все решения: {(тип, значение): 'yes'|'no'}."""
    with connect() as conn:
        rows = conn.execute("SELECT kind, value, verdict FROM channel_verdicts").fetchall()
    return {(r["kind"], r["value"].lower()): r["verdict"] for r in rows}


def precision_by_source() -> list[dict]:
    """Точность каждого источника: сколько его находок человек признал «тем».

    Это и есть цифра, за которую платят. «Юзербот по ФИО» и «телефон с сайта»
    дают контакты разного качества, и пока они свалены в один котёл, непонятно,
    что масштабировать. Считается по размеченным каналам: «не тот» — ошибка
    источника, «тот» — попадание.

    Один аккаунт может быть найден двумя источниками (юзербот и телефон с
    сайта). Такой канал засчитывается обоим: каждый из них действительно его
    нашёл. Поэтому сумма по источникам может быть больше числа решений.
    """
    with connect() as conn:
        verdicts = conn.execute("SELECT kind, value, verdict FROM channel_verdicts").fetchall()
        if not verdicts:
            return []
        rows = conn.execute(
            # Каналы лежат в двух таблицах: личные (channels) и контакты
            # компании (company_channels). Если смотреть только в первую,
            # все решения по общим контактам падают в «источник неизвестен»
            # и отчёт врёт в сторону нуля.
            "SELECT kind, lower(ltrim(value, '@')) AS val, source_kind FROM channels"
            " UNION "
            "SELECT kind, lower(ltrim(value, '@')) AS val, source_kind FROM company_channels"
        ).fetchall()

    origins: dict[tuple[str, str], set[str]] = {}
    for row in rows:
        origins.setdefault((row["kind"], row["val"]), set()).add(row["source_kind"] or "?")

    tally: dict[str, dict[str, int]] = {}
    for row in verdicts:
        key = (row["kind"], row["value"])
        # Канал мог не сохраниться в базу (например, его нашли и сразу сняли),
        # тогда источник неизвестен, но решение всё равно надо учесть.
        for source in origins.get(key) or {"?"}:
            bucket = tally.setdefault(source, {"yes": 0, "no": 0})
            bucket[row["verdict"]] += 1

    out = []
    for source, counts in tally.items():
        total = counts["yes"] + counts["no"]
        out.append({
            "source": source,
            "yes": counts["yes"],
            "no": counts["no"],
            "total": total,
            "precision": round(counts["yes"] / total, 3) if total else 0.0,
        })
    # Сначала то, что чаще подтверждается: с этого и надо начинать масштабирование.
    out.sort(key=lambda item: (-item["precision"], -item["total"]))
    return out


# --------------------------------------------------------------------------
# База вместо повторного сбора
# --------------------------------------------------------------------------
#
# До этого места каждый прогон писал новые строки: одна и та же компания
# попадала в базу столько раз, сколько раз её собирали. На прогонах с 1 по 14
# набралось 98 строк компаний при 26 уникальных доменах — то есть база была
# журналом прогонов, а не базой.
#
# Здесь компания опознаётся по домену, а свежесть считается по времени прогона,
# в котором её последний раз проверяли. Если карточка моложе TTL, её не собирают
# заново, а копируют в текущий прогон: клиент видит готовый контакт, а запросы
# в Telegram и обход сайта не тратятся.


def _age_days(created_at: str) -> float:
    try:
        when = datetime.fromisoformat(str(created_at))
    except (TypeError, ValueError):
        return 1e9
    return (datetime.now() - when).total_seconds() / 86400.0


def _age_text(created_at: str) -> str:
    days = _age_days(created_at)
    if days < 0:
        return "только что"
    if days < 1:
        hours = int(days * 24)
        return "только что" if hours < 1 else f"{hours} ч. назад"
    return f"{int(days)} дн. назад"


def find_reusable(domain: str, name: str, ttl_days: int) -> dict | None:
    """Свежая карточка этой компании из прошлых прогонов, если она есть.

    Ищем по домену: он устойчивее названия («ООО «Ромашка»» и «Ромашка» — одна
    компания). Название — запасной ключ для компаний без домена.
    """
    if ttl_days <= 0:
        return None
    domain = (domain or "").strip().lower()
    name = (name or "").strip()
    if not domain and not name:
        return None

    with connect() as conn:
        if domain:
            row = conn.execute(
                "SELECT c.id, c.name, c.run_id, r.created_at FROM companies c"
                " JOIN runs r ON c.run_id = r.id"
                " WHERE lower(c.domain) = ? AND r.status = 'done'"
                " ORDER BY r.created_at DESC, c.id DESC LIMIT 1",
                (domain,),
            ).fetchone()
        else:
            # Сравнение имён делаем в Python: SQLite `lower()` без ICU не знает
            # кириллицы, и `lower('Ромашка')` возвращает то же самое — поиск
            # по названию молча не находил ничего.
            rows = conn.execute(
                "SELECT c.id, c.name, c.run_id, r.created_at FROM companies c"
                " JOIN runs r ON c.run_id = r.id"
                " WHERE (c.domain = '' OR c.domain IS NULL) AND r.status = 'done'"
                " ORDER BY r.created_at DESC, c.id DESC"
            ).fetchall()
            wanted = name.strip().lower()
            row = next((r for r in rows if (r["name"] or "").strip().lower() == wanted), None)

    if not row:
        return None
    days = _age_days(row["created_at"])
    if days > ttl_days:
        return None

    # Пустую карточку переиспользовать нельзя. Если в прошлый раз сайт отдал
    # таймаут, «свежая» пустота закрепила бы сбой на две недели: компания
    # навсегда осталась бы без контактов, хотя со второй попытки они есть.
    with connect() as conn:
        filled = conn.execute(
            "SELECT (SELECT COUNT(*) FROM people WHERE company_id = ?) AS people,"
            "       (SELECT COUNT(*) FROM company_channels WHERE company_id = ?) AS channels",
            (row["id"], row["id"]),
        ).fetchone()
    if not filled["people"] and not filled["channels"]:
        return None

    return {
        "company_id": row["id"],
        "run_id": row["run_id"],
        "name": row["name"],
        "created_at": row["created_at"],
        "age_days": round(days, 2),
        "age_text": _age_text(row["created_at"]),
        "people": filled["people"],
        "channels": filled["channels"],
    }


def clone_company(src_id: int, run_id: int, signal=None, note: str = "") -> int:
    """Скопировать карточку компании в текущий прогон.

    Копия, а не ссылка: у прогона свой сигнал найма и своя дата, а карточка
    должна остаться неизменной — иначе правка сегодняшнего прогона перепишет
    историю прошлого, по которой уже отдавали контакты.
    """
    with connect() as conn:
        src = conn.execute("SELECT * FROM companies WHERE id = ?", (src_id,)).fetchone()
        if not src:
            raise ValueError(f"компания {src_id} не найдена")

        data = {key: src[key] for key in src.keys()}
        data.pop("id", None)
        data["run_id"] = run_id
        data["reuse_note"] = note
        if signal is not None:
            # Сигнал найма — сегодняшний: компания попала в прогон по новой
            # причине, и показывать причину прошлого прогона неправильно.
            data["strength"] = signal.strength
            data["trigger_vacancies"] = signal.vacancies
            data["total_open"] = signal.total_open
            data["trigger_share"] = signal.trigger_share
            data["employer_id"] = signal.employer_id
            if signal.roles:
                data["roles"] = "; ".join(signal.roles[:5])

        cols = ", ".join(data)
        marks = ", ".join("?" for _ in data)
        cur = conn.execute(f"INSERT INTO companies ({cols}) VALUES ({marks})", tuple(data.values()))
        new_id = int(cur.lastrowid)

        for person in conn.execute("SELECT * FROM people WHERE company_id = ?", (src_id,)).fetchall():
            pdata = {key: person[key] for key in person.keys()}
            pdata.pop("id", None)
            pdata["company_id"] = new_id
            pcols = ", ".join(pdata)
            pmarks = ", ".join("?" for _ in pdata)
            pcur = conn.execute(
                f"INSERT INTO people ({pcols}) VALUES ({pmarks})", tuple(pdata.values())
            )
            new_person_id = int(pcur.lastrowid)

            for ch in conn.execute("SELECT * FROM channels WHERE person_id = ?", (person["id"],)).fetchall():
                cdata = {key: ch[key] for key in ch.keys()}
                cdata.pop("id", None)
                cdata["person_id"] = new_person_id
                ccols = ", ".join(cdata)
                cm = ", ".join("?" for _ in cdata)
                conn.execute(f"INSERT INTO channels ({ccols}) VALUES ({cm})", tuple(cdata.values()))

            for ev in conn.execute("SELECT * FROM evidence WHERE person_id = ?", (person["id"],)).fetchall():
                conn.execute(
                    "INSERT INTO evidence (person_id, source_kind, url, quote) VALUES (?,?,?,?)",
                    (new_person_id, ev["source_kind"], ev["url"], ev["quote"]),
                )

        for cc in conn.execute("SELECT * FROM company_channels WHERE company_id = ?", (src_id,)).fetchall():
            cdata = {key: cc[key] for key in cc.keys()}
            cdata.pop("id", None)
            cdata["company_id"] = new_id
            ccols = ", ".join(cdata)
            cm = ", ".join("?" for _ in cdata)
            conn.execute(f"INSERT INTO company_channels ({ccols}) VALUES ({cm})", tuple(cdata.values()))

        return new_id


def apply_verdicts_to_company(company_id: int, verdicts: dict[tuple[str, str], str]) -> tuple[int, int]:
    """Применить ручные решения к уже сохранённой карточке.

    Нужно на пути «из базы»: копия делается из прошлого прогона, а решения
    могли появиться позже него. Без этого снятый канал вернулся бы вместе
    с копией — то есть петля обходилась бы самым дешёвым путём.

    Возвращает (снято, подтверждено).
    """
    if not verdicts:
        return (0, 0)

    removed = 0
    promoted = 0
    with connect() as conn:
        person_ids = [
            row[0] for row in conn.execute("SELECT id FROM people WHERE company_id = ?", (company_id,))
        ]
        for (kind, value), decision in verdicts.items():
            if decision == "no":
                for pid in person_ids:
                    cur = conn.execute(
                        "DELETE FROM channels WHERE person_id = ? AND kind = ?"
                        " AND lower(ltrim(value, '@')) = ?",
                        (pid, kind, value),
                    )
                    removed += cur.rowcount
                cur = conn.execute(
                    "DELETE FROM company_channels WHERE company_id = ? AND kind = ?"
                    " AND lower(ltrim(value, '@')) = ?",
                    (company_id, kind, value),
                )
                removed += cur.rowcount
            else:
                note = "подтверждено вручную"
                for pid in person_ids:
                    cur = conn.execute(
                        "UPDATE channels SET strength = 2, is_valid = 1, guessed = 0,"
                        " check_note = CASE"
                        "   WHEN instr(check_note, ?) > 0 THEN check_note"
                        "   WHEN check_note = '' THEN ?"
                        "   ELSE ? || '; ' || check_note END"
                        " WHERE person_id = ? AND kind = ? AND lower(ltrim(value, '@')) = ?",
                        (note, note, note, pid, kind, value),
                    )
                    promoted += cur.rowcount
                    # Человек нажал «это тот человек». Значит, ЛПР найден, и
                    # карточка не должна продолжать писать «вероятно» рядом с
                    # подтвержденным каналом: два разных ответа на один вопрос
                    # читаются как поломка, а не как осторожность.
                    if cur.rowcount:
                        conn.execute(
                            "UPDATE people SET verdict = 'yes' WHERE id = ?", (pid,)
                        )
                conn.execute(
                    # У company_channels колонки guessed нет: гипотезы по шаблону
                    # бывают только у человека.
                    "UPDATE company_channels SET strength = 2, is_valid = 1,"
                    " check_note = CASE"
                    "   WHEN instr(check_note, ?) > 0 THEN check_note"
                    "   WHEN check_note = '' THEN ?"
                    "   ELSE ? || '; ' || check_note END"
                    " WHERE company_id = ? AND kind = ? AND lower(ltrim(value, '@')) = ?",
                    (note, note, note, company_id, kind, value),
                )
    return (removed, promoted)


def base_overview(ttl_days: int = 14, owner: str = '') -> dict:
    """Что уже накоплено в базе — независимо от прогонов.

    Нужно, чтобы ответить на вопрос «сколько у нас есть на самом деле»,
    а не «сколько строк мы записали».

    `ttl_days` приходит из конфига: цифра «свежих» не должна быть константой,
    иначе при `ttl_days: 30` в интерфейсе останется четырнадцать дней.
    """
    owner_sql = " AND (r.owner = ? OR r.owner = '')" if owner else ""
    owner_params = (owner,) if owner else ()
    with connect() as conn:
        # Компании считаются по тому же правилу, что выборка «Из базы»: ключ
        # ИНН, потом домен, потом название, пустые карточки не в счет. Пока
        # здесь считались все строки с названием, строка «В базе» обещала 645
        # компаний, а кнопка отдавала 562.
        companies = _base_company_count(conn, owner)
        row = conn.execute(
            "SELECT COUNT(DISTINCT CASE WHEN c.domain <> '' THEN py_lower(c.domain) END) AS domains"
            " FROM companies c JOIN runs r ON c.run_id = r.id"
            " WHERE 1=1" + owner_sql,
            owner_params,
        ).fetchone()
        people = conn.execute(
            "SELECT COUNT(DISTINCT py_lower(p.full_name)) AS people FROM people p"
            " JOIN companies c ON p.company_id = c.id JOIN runs r ON c.run_id = r.id"
            " WHERE 1=1" + owner_sql,
            owner_params,
        ).fetchone()
        contacts = conn.execute(
            # strength >= 2, а не is_valid: is_valid=1 значит «проверка не
            # провалилась», и под это подпадают каналы, где совпало только
            # ФИО. Подтверждён — это когда проверка ответила «да».
            "SELECT COUNT(DISTINCT kind || '|' || lower(ltrim(value, '@'))) AS contacts"
            " FROM channels ch JOIN people p ON ch.person_id = p.id"
            " JOIN companies c ON p.company_id = c.id JOIN runs r ON c.run_id = r.id"
            " WHERE ch.is_valid = 1 AND ch.guessed = 0 AND ch.strength >= 2" + owner_sql,
            owner_params,
        ).fetchone()
        probable = conn.execute(
            "SELECT COUNT(DISTINCT kind || '|' || lower(ltrim(value, '@'))) AS contacts"
            " FROM channels ch JOIN people p ON ch.person_id = p.id"
            " JOIN companies c ON p.company_id = c.id JOIN runs r ON c.run_id = r.id"
            " WHERE ch.is_valid = 1 AND ch.guessed = 0 AND ch.strength = 1" + owner_sql,
            owner_params,
        ).fetchone()
        fresh = conn.execute(
            "SELECT COUNT(DISTINCT py_lower(c.domain)) AS domains FROM companies c"
            " JOIN runs r ON c.run_id = r.id"
            " WHERE r.status = 'done' AND c.domain <> ''"
            # localtime: created_at пишется локальным временем через _now(),
            # а datetime('now') без флага отдает UTC. На UTC+5 граница окна
            # сдвигалась на пять часов, и «свежих» могло стать на день больше.
            "   AND r.created_at >= datetime('now', 'localtime', ?)" + owner_sql,
            (f"-{int(ttl_days)} days",) + owner_params,
        ).fetchone()
    return {
        "companies": companies,
        "domains": row["domains"] or 0,
        "domains_fresh": fresh["domains"] or 0,
        "people": people["people"] or 0,
        "contacts": contacts["contacts"] or 0,
        "contacts_probable": probable["contacts"] or 0,
    }


def _query_tokens(query: str) -> list[str]:
    """Значимые куски запроса: слова от четырёх букв, по пять символов основы.

    Пять символов, а не полное слово, потому что «продаж» должно совпадать и
    с «продажи», и с «продажам». Морфологию в прототипе не разбираем — для
    фильтра по нише этого достаточно.
    """
    words = re.findall(r"[0-9A-Za-zА-Яа-яЁё]+", (query or "").lower())
    return [w[:5] for w in words if len(w) >= 4]


def _row_matches(row, tokens: list[str]) -> bool:
    if not tokens:
        return True
    haystack = " ".join(
        str(row[key] or "") for key in ("name", "industry", "roles", "legal_name")
    ).lower()
    return any(token in haystack for token in tokens)


def _decorate(channel, level: str = "person",
              contact_meta: dict | None = None) -> dict:
    """Строка канала → словарь с человекочитаемым статусом.

    Статус считается здесь, а не в SQL, потому что он зависит от даты
    сегодняшнего дня: `verified` превращается в `probable`, когда истекает
    срок. Хранить его в базе значило бы держать вчерашнюю правду.
    """
    item = dict(channel)
    item["status"] = contact_status.status(item, level)
    item["status_label"] = contact_status.STATUS_LABELS[item["status"]]
    item["reason"] = contact_status.explain(item, level)
    item["is_stale"] = contact_status.is_stale(item)
    item["freshness_status"] = contact_status.freshness_status(item)
    item["freshness_label"] = contact_status.FRESHNESS_LABELS[item["freshness_status"]]
    item["age_days"] = contact_status.age_days(item)
    item["ttl_days"] = contact_status.ttl_days(item)
    meta = contact_meta or {}
    item["check_status"] = meta.get("check_status") or item.get("check_status") or "unchecked"
    item["ownership_status"] = meta.get("ownership_status") or item.get("ownership_status") or "unknown"
    item["ownership_label"] = contact_status.OWNERSHIP_LABELS.get(item["ownership_status"], item["ownership_status"])
    item["conflict_note"] = meta.get("conflict_note") or ""
    item["has_conflict"] = (
        item["ownership_status"] == "conflict" or item["check_status"] == "conflict"
    )
    if item["check_status"] == "stale" and not item["is_stale"]:
        item["is_stale"] = True
        item["freshness_status"] = "stale"
        item["freshness_label"] = contact_status.FRESHNESS_LABELS["stale"]
    if (item.get("kind") or "") == "phone":
        item["pretty"] = phones.pretty(item.get("value") or "")
        item["phone_kind"] = phones.kind_label(item.get("value") or "")
    return item


def _verdict_key(kind: str, value: str) -> tuple[str, str]:
    """Ключ ручного решения: тип и значение без собаки и в нижнем регистре."""
    return ((kind or "").strip().lower(), (value or "").strip().lstrip("@").lower())


def _verdicts_from(conn: sqlite3.Connection) -> dict[tuple[str, str], str]:
    """Все ручные решения из базы: {(тип, значение): 'yes'|'no'}."""
    rows = conn.execute("SELECT kind, value, verdict FROM channel_verdicts").fetchall()
    return {(row["kind"], (row["value"] or "").lower()): row["verdict"] for row in rows}


MANUAL_NOTE = "подтверждено вручную"


def _verdict_channel(channel, verdicts: dict[tuple[str, str], str],
                     level: str = "person") -> dict | None:
    """Канал с учётом ручных решений. `None` значит «не показывать».

    Решения применяются на чтении, а не удалением строк. Удаление чинит
    только ту карточку, где нажали кнопку: в прошлых прогонах и в «Из базы»
    канал оставался, и обещание «больше не появится» ломалось на первом же
    переходе. Здесь один фильтр на все пути чтения.

    «Не тот» не возвращаем вовсе. «Тот» поднимаем до силы 2 и пересчитываем
    статус, иначе рядом с ручным подтверждением осталось бы «вероятно».
    """
    item = _decorate(channel, level)
    if not verdicts:
        return item
    decision = verdicts.get(_verdict_key(item.get("kind"), item.get("value")))
    if decision == "no":
        return None
    if decision == "yes":
        item["strength"] = max(int(item.get("strength") or 0), 2)
        item["is_valid"] = 1
        # Гипотеза по шаблону перестает быть гипотезой: адрес подтвердил
        # человек, открыв страницу. Без этого канал оставался в колонке
        # «Канал-гипотеза» и не поднимал температуру, хотя решение принято.
        item["guessed"] = 0
        note = item.get("check_note") or ""
        if MANUAL_NOTE not in note:
            item["check_note"] = f"{MANUAL_NOTE}; {note}" if note else MANUAL_NOTE
        item["status"] = contact_status.status(item, level)
        item["status_label"] = contact_status.STATUS_LABELS[item["status"]]
        item["reason"] = contact_status.explain(item, level)
    return item


def _domain_family(conn: sqlite3.Connection, domains: list[str]) -> dict[str, dict]:
    """Люди и каналы по домену — со ВСЕХ снимков, а не с последнего.

    Иначе база не накапливается: прогон, который ничего не нашёл, стирает
    найденное раньше. Проверено на данных — `veneziastone.com` терял
    «Воронин Сергей Константинович» именно так.

    Один человек — одна запись на домен (склейка по ФИО), побеждает запись с
    большим score. Один канал — одна запись (склейка по виду и значению),
    побеждает запись с большей силой: если в одном прогоне почта проверена,
    а в другом нет, показывать надо проверенную.
    """
    if not domains:
        return {}
    marks = ",".join("?" * len(domains))
    family = conn.execute(
        f"SELECT id, lower(domain) AS d FROM companies WHERE lower(domain) IN ({marks})",
        domains,
    ).fetchall()
    key_of = {row["id"]: row["d"] for row in family}
    return _family_core(conn, key_of)


def _company_family(conn: sqlite3.Connection, company_ids: list[int]) -> dict[int, dict]:
    """То же самое, но ключ карточки — компания, а не домен.

    Закупки ломают доменную модель: у заказчика из извещения домена нет вовсе.
    Если склеивать по домену, все заказчики попадают в один пустой ключ и
    превращаются в одну карточку. Здесь ключ — id компании, поэтому каждая
    карточка остается своей.
    """
    ids = [int(i) for i in dict.fromkeys(company_ids or []) if i]
    if not ids:
        return {}
    return _family_core(conn, {i: i for i in ids})


def _base_key(alias: str = "c") -> str:
    """Ключ карточки в накопленной базе: ИНН, потом домен, потом название.

    Раньше ключом был домен, и карточки без домена в базу не попадали вовсе:
    заказчики ЕИС и компании из реестра ФНС сайта не имеют, это 92 процента
    накопленного. Получалось, что система собирает по ИНН, а отдает по домену.

    ИНН первым, потому что он один на юрлицо. Домен вторым: он бывает у двух
    юрлиц одной группы. Название последним, как единственное, что остается
    у компании без ИНН и без сайта.
    """
    return (
        f"coalesce(nullif(trim({alias}.inn), ''),"
        f" nullif(py_lower(trim({alias}.domain)), ''), py_lower({alias}.name))"
    )


def _key_family(conn: sqlite3.Connection, keys: list[str]) -> dict[str, dict]:
    """Люди и каналы по ключу базы, со всех снимков, а не с последнего.

    Работает так же, как `_domain_family`, но ключом может быть ИНН или
    название: у компании без сайта другого ключа нет.
    """
    if not keys:
        return {}
    marks = ",".join("?" * len(keys))
    expr = _base_key("c")
    rows = conn.execute(
        f"SELECT c.id, {expr} AS k FROM companies c WHERE {expr} IN ({marks})",
        keys,
    ).fetchall()
    return _family_core(conn, {row["id"]: row["k"] for row in rows})


def _family_core(conn: sqlite3.Connection, key_of: dict[int, object]) -> dict:
    """Люди, каналы и температура по карточкам: id компании -> карточка."""
    if not key_of:
        return {}
    ids = list(key_of)
    idmarks = ",".join("?" * len(ids))

    people = conn.execute(
        f"SELECT * FROM people WHERE company_id IN ({idmarks})"
        " ORDER BY score DESC, id DESC",
        ids,
    ).fetchall()
    channels = conn.execute(
        "SELECT ch.*, p.company_id FROM channels ch JOIN people p ON ch.person_id = p.id"
        f" WHERE p.company_id IN ({idmarks})"
        " ORDER BY ch.is_valid DESC, ch.strength DESC",
        ids,
    ).fetchall()
    company_channels = conn.execute(
        f"SELECT * FROM company_channels WHERE company_id IN ({idmarks})"
        " ORDER BY is_valid DESC, strength DESC",
        ids,
    ).fetchall()

    by_person: dict[int, list] = {}
    for channel in channels:
        by_person.setdefault(channel["person_id"], []).append(channel)

    verdicts = _verdicts_from(conn)
    out: dict = {}
    seen_people: set[tuple] = set()
    seen_company: set[tuple] = set()

    for person in people:
        key_id = key_of.get(person["company_id"], "")
        key = (key_id, (person["full_name"] or "").strip().lower())
        if key in seen_people:
            continue
        seen_people.add(key)
        card = out.setdefault(key_id, {"people": [], "company_channels": []})
        own: dict[tuple, dict] = {}
        for channel in by_person.get(person["id"], []):
            item = _verdict_channel(channel, verdicts, "person")
            if item is None:
                continue
            ckey = ((item["kind"] or "").lower(), (item["value"] or "").lower())
            previous = own.get(ckey)
            if previous is None or int(item["strength"] or 0) > int(previous["strength"] or 0):
                own[ckey] = item
        item = dict(person)
        item["channels"] = sorted(
            own.values(),
            key=lambda c: (
                contact_status_order(c["kind"]),
                -int(c.get("strength") or 0),
            ),
        )
        card["people"].append(item)

    for channel in company_channels:
        item = _verdict_channel(channel, verdicts, "company")
        if item is None:
            continue
        key_id = key_of.get(item["company_id"], "")
        key = (key_id, (item["kind"] or "").lower(), (item["value"] or "").lower())
        if key in seen_company:
            continue
        seen_company.add(key)
        card = out.setdefault(key_id, {"people": [], "company_channels": []})
        card["company_channels"].append(item)

    labels = conn.execute(
        f"SELECT company_id, value FROM statuses WHERE company_id IN ({idmarks})", ids
    ).fetchall()
    label_of: dict = {}
    for row in labels:
        if row["value"]:
            label_of[key_of.get(row["company_id"], "")] = row["value"]

    for key_id, card in out.items():
        card["company_channels"].sort(
            key=lambda c: (contact_status_order(c["kind"]), -int(c.get("strength") or 0))
        )
        card["tier"] = tier_mod.classify(card["people"], card["company_channels"])
        # Дата проверки контакта, а не прогона. Именно из-за этой подмены
        # «свежесть» в отчёте всегда выходила 100%.
        stamps = [
            (c.get("last_checked_at") or c.get("found_at") or "")
            for person in card["people"]
            for c in person["channels"]
        ] + [
            (c.get("last_checked_at") or c.get("found_at") or "")
            for c in card["company_channels"]
        ]
        card["checked_at"] = max((s for s in stamps if s), default="")
        card["label"] = label_of.get(key_id, "")
    return out


def contact_status_order(kind: str) -> int:
    """Порядок каналов в карточке: сверху то, чем реально можно связаться."""
    return CHANNEL_ORDER.get(kind or "", 99)


def _base_company_count(conn: sqlite3.Connection, owner: str = '') -> int:
    """Сколько карточек в накопленной базе — по тому же правилу, что выборка.

    Пустые карточки не считаем: выборка их выбрасывает, а карточка без людей
    и без контактов это след таймаута, а не лид. Число нужно одно на кнопку
    «Из базы», на строку «В базе» и на план поиска: три разных числа об одном
    и том же читаются как ошибка счета.
    """
    expr = _base_key("c")
    row = conn.execute(
        f"SELECT COUNT(*) FROM ("
        f"  SELECT {expr} AS k FROM companies c JOIN runs r ON c.run_id = r.id"
        "   WHERE r.status = 'done'"
        + (" AND (r.owner = ? OR r.owner = '')" if owner else "") +
        "     AND c.id IN (SELECT company_id FROM people"
        "                  UNION SELECT company_id FROM company_channels)"
        "   GROUP BY k"
        ")",
        (owner,) if owner else (),
    ).fetchone()
    return int(row[0] or 0) if row else 0


def count_base_companies() -> int:
    """Сколько компаний в накопленной базе.

    Нужно плану поиска: без этого числа форма не может честно показать
    «Из базы» серым, когда база пуста, и человек жмет кнопку в пустоту.
    """
    with connect() as conn:
        return _base_company_count(conn)


def list_base_companies(limit: int = 50, query: str = "", run_id: int = 0,
                        ids: list[int] | None = None, owner: str = "") -> list[dict]:
    """Компании из накопленной базы — по одной строке на домен.

    Это выдача «без сбора»: если десять клиентов просят одно и то же, все
    десять получают один и тот же список из базы, а внешние API не вызываются.
    Свежие компании идут первыми, потому что у них контакты вероятнее живые.

    Пустые карточки (без людей и без контактов) не отдаются: это следы
    таймаутов, а не лиды.

    Отбор последнего снимка делает SQL, а не Python: база растёт с каждым
    прогоном, и выгружать её целиком ради дедупликации — путь к тому, что
    на миллионе строк выдача начнёт думать минутами.

    `run_id` переключает выборку на один конкретный прогон. Это нужно там, где
    домена нет вовсе: заказчики из закупок живут без сайта, и доменная выборка
    их просто не видит. В этом режиме карточка ключуется компанией, а не
    доменом.
    """
    tokens = _query_tokens(query)
    # Фильтр по нише отсекает часть строк уже после выборки, поэтому берём
    # с запасом — иначе при узком запросе вернётся меньше, чем просили.
    fetch = max(limit * 5, limit + 20) if tokens else limit

    by_id = bool(ids)
    with connect() as conn:
        if by_id:
            # Выгрузка ровно того, что на экране: клиент присылает id строк
            # после всех фильтров. Повторять фильтрацию на сервере значило бы
            # завести вторую копию правил и однажды разойтись с первой.
            marks = ",".join("?" * len(ids))
            owner_sql = " AND (r.owner = ? OR r.owner = '')" if owner else ""
            rows = conn.execute(
                "SELECT c.id, c.name, c.domain, c.industry, c.roles, c.legal_name,"
                "       c.inn, c.ogrn, c.employees, c.vacancy_url, c.trigger_type, c.trigger_date, c.trigger_url, c.trigger_title, c.activity, c.activity_date, r.created_at"
                " FROM companies c JOIN runs r ON c.run_id = r.id"
                f" WHERE c.id IN ({marks}){owner_sql}"
                " ORDER BY c.id DESC",
                tuple(int(i) for i in ids) + ((owner,) if owner else ()),
            ).fetchall()
            family = _company_family(conn, [row["id"] for row in rows])
        elif run_id:
            owner_sql = " AND (r.owner = ? OR r.owner = '')" if owner else ""
            rows = conn.execute(
                "SELECT c.id, c.name, c.domain, c.industry, c.roles, c.legal_name,"
                "       c.inn, c.ogrn, c.employees, c.vacancy_url, c.trigger_type, c.trigger_date, c.trigger_url, c.trigger_title, c.activity, c.activity_date, r.created_at"
                " FROM companies c JOIN runs r ON c.run_id = r.id"
                f" WHERE r.id = ?{owner_sql}"
                " ORDER BY c.id DESC"
                " LIMIT ?",
                (int(run_id),) + ((owner,) if owner else ()) + (fetch,),
            ).fetchall()
            family = _company_family(conn, [row["id"] for row in rows])
        else:
            key = _base_key("c")
            rows = conn.execute(
                f"SELECT c.id, c.name, c.domain, c.industry, c.roles, c.legal_name,"
                f"       c.inn, c.ogrn, c.employees, c.vacancy_url, c.trigger_type, c.trigger_date, c.trigger_url, c.trigger_title, c.activity, c.activity_date, {key} AS base_key, r.created_at"
                " FROM companies c JOIN runs r ON c.run_id = r.id"
                " WHERE r.status = 'done'"
                + (" AND (r.owner = ? OR r.owner = '')" if owner else "") +
                # Оставляем только самый свежий снимок каждой карточки.
                "   AND NOT EXISTS ("
                "     SELECT 1 FROM companies c2 JOIN runs r2 ON c2.run_id = r2.id"
                f"     WHERE {_base_key('c2')} = {key} AND r2.status = 'done'"
                "       AND (r2.created_at > r.created_at"
                "            OR (r2.created_at = r.created_at AND c2.id > c.id))"
                "   )"
                " ORDER BY r.created_at DESC, c.id DESC"
                " LIMIT ?",
                ((owner,) if owner else ()) + (fetch,),
            ).fetchall()
            keys = sorted({row["base_key"] for row in rows if row["base_key"]})
            family = _key_family(conn, keys)

    out: list[dict] = []
    for row in rows:
        domain = (row["domain"] or "").lower()
        card = family.get(row["id"] if (run_id or by_id) else row["base_key"]) or {
            "people": [], "company_channels": []
        }
        people = card["people"]
        company_channels = card["company_channels"]
        # Пустая карточка — след таймаута, а не лид. Но пустой последний
        # снимок при непустой истории — это лид, который уже нашли.
        if not people and not company_channels:
            continue
        if not _row_matches(row, tokens):
            continue
        verified = sum(
            1 for person in people for channel in person["channels"]
            if channel["status"] == "verified"
        )
        usable = sum(
            1 for person in people for channel in person["channels"]
            if channel["status"] in ("verified", "probable")
        )
        item = dict(row)
        item["people"] = len(people)
        item["contacts"] = usable
        item["contacts_verified"] = verified
        item["contacts_probable"] = usable - verified
        item["company_contacts"] = sum(
            1 for channel in company_channels if channel["status"] != "rejected"
        )
        item["age_days"] = round(_age_days(row["created_at"]), 2)
        item["age_text"] = _age_text(row["created_at"])
        # Дата проверки контакта, а не прогона. Это разные вещи: прогон мог
        # пройти вчера, а найденный в нём контакт опубликован три года назад.
        item["checked_at"] = card.get("checked_at") or ""
        item["checked_days"] = contact_status.days_since(card.get("checked_at") or "")
        item.update(card.get("tier") or {})
        out.append(item)
        if len(out) >= limit:
            break
    return out


# Порядок предпочтения каналов: сначала то, что реально читают.
_CHANNEL_ORDER = ["telegram", "email", "vk", "github", "habr", "tenchat",
                  "linkedin", "x", "ok", "dzen", "site"]


def _source_of(channels: list[dict]) -> str:
    """Ссылка на публикацию, из которой взят канал.

    У закупок это ссылка на извещение, у компаний из списка её нет — и
    колонка «Источник» оставалась пустой у всех. Ссылка лежит у самого
    канала (`source_url`), туда и смотрим: сначала среди подтверждённых,
    потом среди любых, но не среди догадок по шаблону.
    """
    for channel in channels or []:
        if channel.get("guessed"):
            continue
        url = (channel.get("source_url") or "").strip()
        if url:
            return url
    for channel in channels or []:
        url = (channel.get("source_url") or "").strip()
        if url:
            return url
    return ""


def export_rows(query: str = "", limit: int = 500, run_id: int = 0,
                ids: list[int] | None = None, owner: str = "") -> list[dict]:
    """База ЛПР в виде таблицы: строка — человек, колонки — каналы.

    `run_id` выгружает ровно то, что человек видит на экране после прогона.
    Без него выгрузка шла по накопленной базе и возвращала совсем другой
    список: таблица показывала закупки, а файл — компании из прошлых прогонов.

    Зачем отдельно от `list_base_companies`. Тот запрос отвечает «что у нас
    есть» — компаниями и счётчиками. Клиенту нужен другой ответ: кому писать,
    куда писать и чем это подтверждено. Один человек — одна строка, потому что
    именно в таком виде это уходит в рассылку и в CRM.

    Компания без людей, но с контактами (почта отдела продаж, телеграм
    компании) остаётся в выгрузке одной строкой с пустым ФИО: это не ЛПР, но
    это работающая точка входа, и терять её нельзя.

    Строка сортируется по температуре: горячие наверху. Клиент открывает файл
    и сразу видит, с кого начинать, а не алфавитный список.
    """
    companies = list_base_companies(limit=limit, query=query, run_id=run_id, ids=ids, owner=owner)
    if not companies:
        return []
    with connect() as conn:
        if run_id or ids:
            family = _company_family(conn, [c["id"] for c in companies])
        else:
            family = _key_family(
                conn, sorted({c.get("base_key") or "" for c in companies if c.get("base_key")})
            )

    def kind_map(channels) -> dict[str, str]:
        """Разложить каналы по видам.

        Отклонённые и гипотезы по шаблону сюда не попадают: гипотеза в колонке
        «Email» рядом с настоящей почтой — это письмо в никуда и вывод, что
        инструмент врёт. Гипотезы уходят в отдельную колонку.
        """
        out: dict[str, list[str]] = {}
        for channel in channels:
            if channel["status"] == "rejected" or channel.get("guessed"):
                continue
            out.setdefault(channel["kind"], []).append(channel["value"])
        return {kind: "; ".join(dict.fromkeys(values)) for kind, values in out.items()}

    def guessed_list(channels) -> str:
        return "; ".join(
            f"{channel['kind']}:{channel['value']}"
            for channel in channels
            if channel.get("guessed")
        )

    def socials_of(kinds: dict[str, str]) -> str:
        return "; ".join(
            f"{kind}:{value}" for kind, value in kinds.items()
            if kind not in {"telegram", "email", "phone"}
        )

    rows: list[dict] = []
    for company in companies:
        card = family.get(
            company["id"] if (run_id or ids) else company.get("base_key")
        ) or {
            "people": [], "company_channels": [], "tier": {}, "checked_at": "", "label": "",
        }
        tier = card.get("tier") or {}
        company_kinds = kind_map(card["company_channels"])
        # Телефон в этой колонке не нужен: под него есть отдельный столбец
        # «Телефон» и столбец «Чей номер». Иначе в выгрузке один и тот же
        # номер стоит дважды, и клиент не понимает, контактов два или один.
        company_contacts = "; ".join(
            f"{kind}:{value}" for kind, value in company_kinds.items() if kind != "phone"
        )
        common = {
            "company_id": company["id"],
            "company": company["name"],
            "domain": company["domain"],
            "industry": company.get("industry", ""),
            "tier": tier.get("tier_label", ""),
            "tier_hint": tier.get("tier_hint", ""),
            "priority": tier.get("priority", 0),
            # Номер в файле остается машинным: выгрузку импортируют в CRM,
            # а «+7 353 239-91-66» там не разбирается. Человеческий вид
            # показывает таблица, она форматирует на своей стороне.
            "company_phone": (company_kinds.get("phone") or "").split(";")[0].strip(),
            "company_contacts": company_contacts,
            "status": card.get("label", ""),
            "checked_at": (card.get("checked_at") or "")[:10],
            # Ссылка на публикацию, из которой взят повод. ТЗ требует, чтобы
            # в выгрузке у каждой строки было чем подтвердить, откуда она.
            "source_url": company.get("vacancy_url") or company.get("trigger_url") or "",
            "trigger_type": TRIGGER_LABELS.get(company.get("trigger_type") or "", company.get("trigger_type") or ""),
            "trigger_date": company.get("trigger_date") or "",
            "activity": company.get("activity") or "",
            "inn": company.get("inn") or "",
            "ogrn": company.get("ogrn") or "",
            "employees": company.get("employees") or "",
        }

        if not card["people"]:
            only_phone = (company_kinds.get("phone") or "").split(";")[0].strip()
            rows.append({
                **common,
                "person": "",
                "role": "",
                "role_class": "",
                "score": "",
                "verdict": "",
                "phone": only_phone,
                "phone_owner": phones.owner(only_phone, "company") if only_phone else "",
                "telegram": company_kinds.get("telegram", ""),
                "whatsapp": company_kinds.get("whatsapp", ""),
                "email": company_kinds.get("email", ""),
                "socials": socials_of(company_kinds),
                "other_channels": "",
                "evidence": "",
                "note": "контакты компании, персональный ЛПР не найден",
                "source_url": _source_of(card["company_channels"])
                or common["source_url"]
                or (f"https://{company['domain']}" if company.get("domain") else ""),
            })
            continue

        for person in card["people"]:
            kinds = kind_map(person["channels"])
            # Телефон обязателен. Если у человека своего номера нет, в колонку
            # встает номер компании: без него строка не годится для звонка,
            # а именно за звонок клиент и платит. Чей номер, видно в соседней
            # колонке, поэтому общий номер не выдается за личный.
            #
            # В колонку идет один номер, а не склейка через «;»: файл читает
            # CRM, и «79161234567; 74951234567» там не разбирается ни во что.
            phone = (kinds.get("phone") or "").split(";")[0].strip()
            phone_owner = phones.owner(phone, "person") if phone else ""
            if not phone:
                phone = (company_kinds.get("phone") or "").split(";")[0].strip()
                phone_owner = phones.owner(phone, "company") if phone else ""
            rows.append({
                **common,
                "person": person["full_name"],
                "role": person["role"],
                "role_class": person["role_class"],
                "score": person["score"],
                "verdict": person["verdict"],
                "phone": phone,
                "phone_owner": phone_owner,
                "telegram": kinds.get("telegram", ""),
                "whatsapp": kinds.get("whatsapp", "") or company_kinds.get("whatsapp", ""),
                "email": kinds.get("email", ""),
                "socials": socials_of(kinds),
                "other_channels": guessed_list(person["channels"]),
                "evidence": "",
                "note": person["reasons"] or "",
                "source_url": _source_of(person["channels"])
                or _source_of(card["company_channels"])
                or common["source_url"]
                or (f"https://{company['domain']}" if company.get("domain") else ""),
            })

    # Строка без единого канала — не лид: звонить некуда. ТЗ прямо требует,
    # чтобы в выгрузке у каждой строки был хотя бы один канал. Такие строки
    # остаются в базе (человека нашли, канал ещё предстоит добрать), но в файл
    # для обзвона не попадают.
    rows = [
        row for row in rows
        if row.get("phone") or row.get("email") or row.get("telegram")
        or row.get("socials") or row.get("company_contacts")
    ]

    rows.sort(key=lambda row: (
        TIER_SORT.get(row.get("tier", ""), 9),
        -int(row.get("priority") or 0),
    ))
    return rows


TRIGGER_LABELS = {"hh": "вакансия", "tender": "закупка", "news": "новость"}

EXPORT_COLUMNS = [
    ("tier", "Потенциал"),
    ("priority", "Приоритет"),
    ("company", "Компания"),
    ("domain", "Домен"),
    ("industry", "Отрасль"),
    ("person", "ФИО"),
    ("role", "Должность"),
    ("role_class", "Класс роли"),
    ("score", "Score"),
    ("verdict", "Вердикт"),
    ("phone", "Телефон"),
    ("phone_owner", "Чей номер"),
    ("telegram", "Telegram"),
    ("whatsapp", "WhatsApp"),
    ("email", "Email"),
    ("socials", "Соцсети"),
    ("other_channels", "Каналы-гипотезы"),
    ("company_contacts", "Контакты компании"),
    ("tier_hint", "Что делать"),
    ("status", "Метка"),
    ("checked_at", "Проверено"),
    ("note", "Основание"),
    ("source_url", "Источник"),
    ("trigger_type", "Повод"),
    ("trigger_date", "Дата повода"),
    ("activity", "Активность"),
    ("inn", "ИНН"),
    ("ogrn", "ОГРН"),
    ("employees", "Численность"),
]

# Порядок в выгрузке: клиент открывает файл и начинает сверху.
TIER_SORT = {"Горячий": 0, "Тёплый": 1, "Холодный": 2, "Нет данных": 3}


# --------------------------------------------------------------- модель данных
# PersonCompany (человек ↔ компания, многие-ко-многим), Contact (самостоятельный
# контакт, может быть связан с несколькими людьми и компаниями), Evidence
# (доказательство с датами и основанием), Source (реестр источников), Job
# (задание обработки). Старые таблицы не тронуты — они читаются интерфейсом.

def link_person_company(conn, person_id: int, company_id: int, role: str = "",
                        link_type: str = "works", source: str = "",
                        confidence: float = 0.0, actual: int = 1,
                        status: str = "") -> None:
    act = 1 if actual else 0
    resolved_status = status
    if not resolved_status:
        existing = conn.execute(
            "SELECT actual, source, status FROM person_companies"
            " WHERE person_id = ? AND company_id = ? AND role = ?",
            (person_id, company_id, role or ""),
        ).fetchone()
        if existing and int(existing["actual"]) != act and (existing["source"] or "") != (source or ""):
            resolved_status = "conflict"
        elif existing and existing["status"] == "conflict" and (existing["source"] or "") != (source or ""):
            resolved_status = "conflict"
        else:
            resolved_status = "active" if act else "stale"
    conn.execute(
        "INSERT INTO person_companies (person_id, company_id, role, link_type, source,"
        " confidence, actual, status, updated_at) VALUES (?,?,?,?,?,?,?,?,datetime('now'))"
        " ON CONFLICT(person_id, company_id, role) DO UPDATE SET"
        " link_type=excluded.link_type, source=excluded.source,"
        " confidence=excluded.confidence, actual=excluded.actual,"
        " status=excluded.status, updated_at=datetime('now')",
        (person_id, company_id, role or "", link_type or "works", source or "",
         round(float(confidence or 0), 3), act, resolved_status),
    )


def add_contact(conn, kind: str, raw_value: str, value: str,
                check_status: str = "unchecked", ownership_status: str = "unknown",
                source_kind: str = "", source_url: str = "", note: str = "",
                entity_type: str = "", entity_id: int | None = None,
                role: str = "owner") -> int:
    """Найти или создать контакт и связать его с сущностью.

    Один и тот же номер может принадлежать человеку и компании — строка
    контакта одна, а связей несколько (contact_links).
    Фиксирует конфликты источников: два разных человека-владельца или
    противоречивые статусы проверки (format_ok vs invalid).
    """
    row = conn.execute(
        "SELECT id, check_status, ownership_status, source_kind, conflict_note"
        " FROM contacts WHERE kind = ? AND value = ?",
        (kind, value),
    ).fetchone()
    if row:
        contact_id = int(row["id"])
        new_check = row["check_status"] or "unchecked"
        new_owner = row["ownership_status"] or "unknown"
        conflict_note = row["conflict_note"] or ""
        if ({new_check, check_status} == {"format_ok", "invalid"}):
            new_check = "conflict"
            conflict_note = (
                f"противоречие проверки: {row['source_kind'] or '?'}={row['check_status']}"
                f" vs {source_kind or '?'}={check_status}"
            )
        elif check_status in ("format_ok", "invalid", "stale") and new_check == "unchecked":
            new_check = check_status
        if entity_type == "person" and entity_id and (role or "owner") == "owner":
            other = conn.execute(
                "SELECT entity_id FROM contact_links"
                " WHERE contact_id = ? AND entity_type = 'person' AND entity_id != ? AND role = 'owner'",
                (contact_id, int(entity_id)),
            ).fetchone()
            if other:
                new_owner = "conflict"
                conflict_note = (
                    f"противоречие принадлежности: разные люди ({other['entity_id']} и {int(entity_id)})"
                )
        if new_owner != "conflict" and ownership_status == "confirmed" and new_owner in ("unknown", "unconfirmed"):
            new_owner = "confirmed"
        conn.execute(
            "UPDATE contacts SET last_checked = datetime('now'),"
            " check_status = ?, ownership_status = ?, conflict_note = ? WHERE id = ?",
            (new_check, new_owner, conflict_note, contact_id),
        )
    else:
        cur = conn.execute(
            "INSERT INTO contacts (kind, raw_value, value, check_status, ownership_status,"
            " source_kind, source_url, first_seen, last_checked, note, conflict_note)"
            " VALUES (?,?,?,?,?,?,?,datetime('now'),datetime('now'),?,'')",
            (kind, raw_value or value, value, check_status, ownership_status,
             source_kind, source_url, note or ""),
        )
        contact_id = int(cur.lastrowid)
    if entity_type and entity_id:
        conn.execute(
            "INSERT OR IGNORE INTO contact_links (contact_id, entity_type, entity_id, role)"
            " VALUES (?,?,?,?)",
            (contact_id, entity_type, int(entity_id), role or "owner"),
        )
    return contact_id


def mark_stale_contacts(conn) -> dict[str, int]:
    """Пометить устаревшие контакты и неактуальные связи person_companies."""
    rows = conn.execute(
        "SELECT id, kind, source_kind, last_checked, first_seen, check_status FROM contacts"
        " WHERE check_status NOT IN ('invalid', 'conflict', 'stale')"
    ).fetchall()
    stale_contacts = 0
    for r in rows:
        stamp = r["last_checked"] or r["first_seen"] or ""
        ttl = contact_status.TTL_DAYS.get(r["source_kind"] or "", contact_status.DEFAULT_TTL)
        age = contact_status.days_since(stamp)
        if age is not None and age > ttl:
            conn.execute("UPDATE contacts SET check_status = 'stale' WHERE id = ?", (r["id"],))
            stale_contacts += 1
    cur = conn.execute(
        "UPDATE person_companies SET status = 'stale'"
        " WHERE actual = 0 AND status NOT IN ('stale', 'conflict')"
    )
    return {"contacts": stale_contacts, "links": int(cur.rowcount or 0)}


def add_evidence(conn, entity_type: str, entity_id: int, fact: str = "",
                 source_name: str = "", source_type: str = "", url: str = "",
                 quote: str = "", context: str = "", method: str = "",
                 match_basis: str = "", reliability: str = "",
                 published_at: str = "") -> int:
    cur = conn.execute(
        "INSERT INTO evidences (entity_type, entity_id, fact, source_name, source_type,"
        " url, quote, context, method, match_basis, reliability, published_at, received_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,datetime('now'))",
        (entity_type, int(entity_id), fact or "", source_name or "", source_type or "",
         url or "", quote or "", context or "", method or "", match_basis or "",
         reliability or "", published_at or ""),
    )
    return int(cur.lastrowid)


# Реестр источников: имя, тип, адаптер, статус, примечание.
SOURCE_DEFAULTS = (
    ("dadata", "registry", "leadgen/dadata.py", "ok", "ЕГРЮЛ по ИНН: реквизиты, руководитель", "", "бесплатный тариф"),
    ("fns", "registry", "leadgen/fns.py", "ok", "Реестр ФНС/МСП по ОКВЭД и региону", "капча по IP", "бесплатно"),
    ("eis", "tenders", "leadgen/tenders.py", "ok", "Закупки ЕИС: контактное лицо, почта, телефон", "", "бесплатно"),
    ("website", "site", "leadgen/sources.py", "ok", "Сайт компании: ФИО, роли, контакты", "", "бесплатно"),
    ("firecrawl", "search", "leadgen/firecrawl.py", "ok", "Поиск сайта и новостей", "1000 кредитов/мес бесплатно", "ключ FIRECRAWL_API_KEY"),
    ("hh", "jobs", "leadgen/hh.py", "ok", "Вакансии hh: маркер активности", "", "бесплатно"),
    ("telegram", "messenger", "leadgen/telegram_userbot.py", "ok", "Telegram по ФИО и номеру (userbot)", "лимиты аккаунта", "бесплатно"),
    ("whatsapp", "messenger", "leadgen/whatsapp.py", "ok", "Проверка номера в WhatsApp", "", "бесплатно"),
    ("vk", "social", "leadgen/vk.py", "needs_key", "Профили VK", "", "нужен токен VK API"),
    ("dadata_contacts", "contacts", "leadgen/dadata.py", "needs_key", "Личные контакты ЛПР (Подбор персоналии)", "", "платный"),
    ("dadata_email", "verify", "leadgen/verify.py", "needs_key", "Проверка почты DaData", "", "20 коп./адрес"),
    ("kontur", "registry", "leadgen/providers.py", "needs_key", "Контур.Фокус (провайдер юрлиц)", "", "платный"),
    ("finance", "finance", "leadgen/finance.py", "needs_key", "Финансы: выручка/прибыль по годам", "", "нужен DaData Расширенный / Контур.Фокус"),
    ("maigret", "social", "leadgen/maigret.py", "needs_key", "Одноклассники, Instagram, Threads и др. через Maigret", "только через немецкий сервер", "нужен доступ к серверу"),
)


def seed_sources() -> None:
    """Заполнить реестр источников статусами по умолчанию (идемпотентно)."""
    with connect() as conn:
        for name, kind, adapter, status, note, limits, cost in SOURCE_DEFAULTS:
            conn.execute(
                "INSERT INTO sources (name, kind, adapter, status, note, limits, cost, updated_at)"
                " VALUES (?,?,?,?,?,?,?,datetime('now'))"
                " ON CONFLICT(name) DO UPDATE SET kind=excluded.kind, adapter=excluded.adapter,"
                " status=excluded.status, note=excluded.note, limits=excluded.limits,"
                " cost=excluded.cost, updated_at=datetime('now')",
                (name, kind, adapter, status, note, limits, cost),
            )


def note_source_call(name: str, ok: bool = True, ms: int = 0) -> None:
    """Учесть обращение к источнику: вызовы, ошибки, время."""
    with connect() as conn:
        conn.execute(
            "INSERT INTO sources (name, calls, ok_calls, errors, total_ms, last_call, updated_at)"
            " VALUES (?,1,?,?,?,datetime('now'),datetime('now'))"
            " ON CONFLICT(name) DO UPDATE SET calls=calls+1, ok_calls=ok_calls+?,"
            " errors=errors+?, total_ms=total_ms+?, last_call=datetime('now'),"
            " updated_at=datetime('now')",
            (name, 1 if ok else 0, 0 if ok else 1, int(ms or 0),
             1 if ok else 0, 0 if ok else 1, int(ms or 0)),
        )


def list_sources() -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM sources ORDER BY name").fetchall()
    return [dict(row) for row in rows]


def set_source_status(name: str, status: str, note: str = "") -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE sources SET status = ?, note = CASE WHEN ? != '' THEN ? ELSE note END,"
            " updated_at = datetime('now') WHERE name = ?",
            (status, note, note, name),
        )


def create_job(run_id: int, company_name: str, company_key: str = "",
               company_id: int | None = None, max_attempts: int = 3) -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO jobs (run_id, company_id, company_name, company_key, max_attempts,"
            " created_at) VALUES (?,?,?,?,?,datetime('now'))",
            (run_id, company_id, company_name or "", company_key or "", int(max_attempts)),
        )
        return int(cur.lastrowid)


def list_jobs(run_id: int | None = None, limit: int = 100) -> list[dict]:
    with connect() as conn:
        if run_id:
            rows = conn.execute("SELECT * FROM jobs WHERE run_id = ? ORDER BY id DESC LIMIT ?",
                                (int(run_id), limit)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(row) for row in rows]


def claim_next_job(worker: str = "") -> dict | None:
    """Взять одно задание в работу: pending или упавшее с остатком попыток."""
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM jobs WHERE stage = 'pending' AND attempts < max_attempts"
            " ORDER BY id LIMIT 1"
        ).fetchone()
        if not row:
            return None
        conn.execute(
            "UPDATE jobs SET stage = 'running', attempts = attempts + 1,"
            " started_at = datetime('now'), worker = ? WHERE id = ?",
            (worker or "", row["id"]),
        )
        fresh = conn.execute("SELECT * FROM jobs WHERE id = ?", (row["id"],)).fetchone()
        return dict(fresh) if fresh else None


def finish_job(job_id: int, stage: str = "done", error: str = "", step: str = "") -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE jobs SET stage = ?, error = ?, step = CASE WHEN ? != '' THEN ? ELSE step END,"
            " finished_at = datetime('now') WHERE id = ?",
            (stage, error or "", step, step, int(job_id)),
        )


def start_job(job_id: int, worker: str = "") -> None:
    """Отметить задание взятым в работу (попытка +1)."""
    with connect() as conn:
        conn.execute(
            "UPDATE jobs SET stage = 'running', attempts = attempts + 1,"
            " started_at = datetime('now'), worker = ? WHERE id = ?",
            (worker or "", int(job_id)),
        )


def recover_jobs() -> int:
    """Задания, зависшие в running после перезапуска процесса.

    В свежем процессе идти они не могут: возвращаем в pending, пока есть
    попытки, иначе помечаем ошибкой — бесконечных повторов не будет.
    """
    with connect() as conn:
        cur = conn.execute(
            "UPDATE jobs SET stage = CASE WHEN attempts < max_attempts THEN 'pending' ELSE 'error' END,"
            " error = CASE WHEN attempts < max_attempts THEN error ELSE 'прервано перезапуском' END,"
            " worker = '' WHERE stage = 'running'"
        )
        return cur.rowcount


def cancel_run_jobs(run_id: int) -> None:
    """Отменить незавершённые задания прогона."""
    with connect() as conn:
        conn.execute(
            "UPDATE jobs SET stage = 'cancelled', finished_at = datetime('now')"
            " WHERE run_id = ? AND stage IN ('pending', 'running')",
            (int(run_id),),
        )


def run_cancelled(run_id: int) -> bool:
    """Пользователь нажал «остановить» — прогон помечен cancelled."""
    with connect() as conn:
        row = conn.execute("SELECT status FROM runs WHERE id = ?", (int(run_id),)).fetchone()
    return bool(row) and row["status"] == "cancelled"


def job_stats(run_id: int) -> dict:
    with connect() as conn:
        rows = conn.execute(
            "SELECT stage, COUNT(*) AS n FROM jobs WHERE run_id = ? GROUP BY stage",
            (int(run_id),),
        ).fetchall()
    return {row["stage"]: row["n"] for row in rows}


def export_xlsx(query: str = "", limit: int = 500, run_id: int = 0,
                ids: list[int] | None = None, owner: str = "") -> bytes:
    """XLSX с отдельными листами по ТЗ: компании, люди, связи, контакты,
    доказательства, источники, ошибки обработки.

    Неподтверждённые контакты не выкидываются: они остаются со своим статусом
    (check_status / ownership_status), чтобы клиент видел разницу.
    """
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    rows = export_rows(query=query, limit=limit, run_id=run_id, ids=ids, owner=owner)
    company_ids = sorted({int(r["company_id"]) for r in rows if r.get("company_id")})

    wb = Workbook()
    wb.remove(wb.active)

    def add_sheet(title: str, header: list[str], data: list[list]) -> None:
        ws = wb.create_sheet(title[:31])
        ws.append(header)
        for cell in ws[1]:
            cell.font = Font(bold=True)
        for item in data:
            ws.append(["" if v is None else v for v in item])
        for i in range(1, len(header) + 1):
            width = max((len(str(ws.cell(row=r, column=i).value or "")) for r in range(1, ws.max_row + 1)), default=10)
            ws.column_dimensions[get_column_letter(i)].width = min(60, max(12, width + 2))
        ws.freeze_panes = "A2"

    # 1. Компании
    seen: dict[int, dict] = {}
    for r in rows:
        cid = r.get("company_id")
        if cid and cid not in seen:
            seen[cid] = r
    add_sheet(
        "Компании",
        ["ID", "Компания", "Сайт", "ИНН", "ОГРН", "Отрасль", "Город", "Температура",
         "Повод", "Дата повода", "Активность", "Телефон", "Почта", "Telegram", "Численность"],
        [[cid, c.get("company", ""), c.get("domain", ""), c.get("inn", ""), c.get("ogrn", ""),
          c.get("industry", ""), c.get("city", ""), c.get("tier", ""), c.get("trigger_type", ""),
          c.get("trigger_date", ""), c.get("activity", ""), c.get("phone", ""),
          c.get("email", ""), c.get("telegram", ""), c.get("employees", "")]
         for cid, c in seen.items()],
    )

    # 2. Люди
    add_sheet(
        "Люди",
        ["Компания", "ФИО", "Должность", "Класс роли", "Оценка", "Вердикт", "Телефон",
         "Чей номер", "Telegram", "WhatsApp", "Email", "Соцсети", "Гипотезы"],
        [[r.get("company", ""), r.get("person", ""), r.get("role", ""), r.get("role_class", ""),
          r.get("score", ""), r.get("verdict", ""), r.get("phone", ""), r.get("phone_owner", ""),
          r.get("telegram", ""), r.get("whatsapp", ""), r.get("email", ""), r.get("socials", ""),
          r.get("other_channels", "")] for r in rows if r.get("person")],
    )

    with connect() as conn:
        # 3. Связи компаний и людей
        links = []
        if company_ids:
            marks = ",".join("?" * len(company_ids))
            links = conn.execute(
                f"SELECT pc.*, p.full_name, c.name AS company_name FROM person_companies pc"
                f" JOIN people p ON p.id = pc.person_id JOIN companies c ON c.id = pc.company_id"
                f" WHERE pc.company_id IN ({marks}) ORDER BY pc.id",
                company_ids,
            ).fetchall()
        add_sheet(
            "Связи",
            ["Человек", "Компания", "Должность", "Тип связи", "Источник", "Уверенность",
             "Актуальна", "Дата с", "Дата по", "Обновлено"],
            [[l["full_name"], l["company_name"], l["role"], l["link_type"], l["source"],
              l["confidence"], "да" if l["actual"] else "нет", l["date_from"], l["date_to"],
              l["updated_at"]] for l in links],
        )

        # 4. Контакты
        contacts = []
        if company_ids:
            marks = ",".join("?" * len(company_ids))
            contacts = conn.execute(
                f"SELECT cl.entity_type, cl.entity_id, cl.role AS link_role, ct.* FROM contact_links cl"
                f" JOIN contacts ct ON ct.id = cl.contact_id"
                f" WHERE (cl.entity_type = 'company' AND cl.entity_id IN ({marks}))"
                f"    OR (cl.entity_type = 'person' AND cl.entity_id IN"
                f"        (SELECT id FROM people WHERE company_id IN ({marks})))"
                f" ORDER BY ct.id",
                company_ids + company_ids,
            ).fetchall()
        add_sheet(
            "Контакты",
            ["Кому", "Тип", "Исходное значение", "Нормализовано", "Проверка", "Принадлежность",
             "Источник", "URL", "Первое появление", "Последняя проверка", "Примечание"],
            [[("компания" if c["entity_type"] == "company" else "человек") + " #" + str(c["entity_id"]),
              c["kind"], c["raw_value"], c["value"], c["check_status"], c["ownership_status"],
              c["source_kind"], c["source_url"], c["first_seen"], c["last_checked"], c["note"]]
             for c in contacts],
        )

        # 5. Доказательства
        evidences = []
        if company_ids:
            marks = ",".join("?" * len(company_ids))
            evidences = conn.execute(
                f"SELECT * FROM evidences WHERE (entity_type = 'company' AND entity_id IN ({marks}))"
                f" OR (entity_type = 'person' AND entity_id IN"
                f"     (SELECT id FROM people WHERE company_id IN ({marks}))) ORDER BY id",
                company_ids + company_ids,
            ).fetchall()
        add_sheet(
            "Доказательства",
            ["Сущность", "ID", "Факт", "Источник", "Тип источника", "URL", "Цитата", "Контекст",
             "Метод", "Основание сопоставления", "Достоверность", "Опубликовано", "Получено"],
            [[e["entity_type"], e["entity_id"], e["fact"], e["source_name"], e["source_type"],
              e["url"], e["quote"], e["context"], e["method"], e["match_basis"], e["reliability"],
              e["published_at"], e["received_at"]] for e in evidences],
        )

        # 6. Источники
        srcs = conn.execute("SELECT * FROM sources ORDER BY name").fetchall()
        add_sheet(
            "Источники",
            ["Название", "Тип", "Адаптер", "Статус", "Примечание", "Лимиты", "Стоимость",
             "Вызовов", "Успешных", "Ошибок", "Время, мс", "Последний вызов"],
            [[x["name"], x["kind"], x["adapter"], x["status"], x["note"], x["limits"], x["cost"],
              x["calls"], x["ok_calls"], x["errors"], x["total_ms"], x["last_call"]] for x in srcs],
        )

        # 7. Ошибки и ограничения обработки
        jobs = conn.execute(
            "SELECT * FROM jobs WHERE stage IN ('error', 'cancelled') ORDER BY id DESC LIMIT 500"
        ).fetchall()
        add_sheet(
            "Ошибки",
            ["Прогон", "Компания", "Этап", "Попытки", "Ошибка", "Создано", "Завершено"],
            [[j["run_id"], j["company_name"], j["stage"], j["attempts"], j["error"],
              j["created_at"], j["finished_at"]] for j in jobs],
        )

    import io as _io

    buffer = _io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def add_news_publication(company_id: int, run_id: int | None, title: str, url: str,
                         source: str = "", snippet: str = "", published_at: str = "",
                         event_type: str = "", relevance: float | None = None,
                         analyzed: int = 0) -> int:
    """Сохранить публикацию о компании (дубли по URL отсекаются)."""
    with connect() as conn:
        conn.execute(
            "INSERT INTO news_publications (company_id, run_id, title, url, source, snippet,"
            " published_at, found_at, event_type, relevance, analyzed)"
            " VALUES (?,?,?,?,?,?,?,datetime('now'),?,?,?)"
            " ON CONFLICT(company_id, url) DO UPDATE SET title=excluded.title,"
            " snippet=excluded.snippet, published_at=excluded.published_at,"
            " event_type=CASE WHEN excluded.event_type != '' THEN excluded.event_type ELSE event_type END,"
            " relevance=COALESCE(excluded.relevance, relevance), analyzed=excluded.analyzed",
            (int(company_id), run_id, title or "", url or "", source or "", snippet or "",
             published_at or "", event_type or "", relevance, 1 if analyzed else 0),
        )
        row = conn.execute(
            "SELECT id FROM news_publications WHERE company_id = ? AND url = ?",
            (int(company_id), url or ""),
        ).fetchone()
        if url:
            dup = conn.execute(
                "SELECT id FROM evidences WHERE entity_type = 'company' AND entity_id = ? AND fact = 'news' AND url = ?",
                (int(company_id), url),
            ).fetchone()
            if not dup:
                add_evidence(
                    conn, "company", int(company_id), fact="news",
                    source_name=source or "news", source_type="news",
                    url=url, quote=title or "", context=snippet or "",
                    method="news_search", match_basis="company_name",
                    reliability="probable", published_at=published_at or "",
                )
        return int(row["id"]) if row else 0


def list_news_publications(company_id: int) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM news_publications WHERE company_id = ? ORDER BY published_at DESC, id DESC",
            (int(company_id),),
        ).fetchall()
    return [dict(row) for row in rows]


def log_action(email: str, action: str, entity: str = "", entity_id: int | None = None,
               detail: str = "") -> None:
    """Записать действие пользователя (например, выгрузку базы)."""
    with connect() as conn:
        conn.execute(
            "INSERT INTO audit_log (email, action, entity, entity_id, detail, created_at)"
            " VALUES (?,?,?,?,?,datetime('now'))",
            (email or "", action, entity or "", entity_id, (detail or "")[:500]),
        )


def list_audit(email: str = "", limit: int = 100) -> list[dict]:
    with connect() as conn:
        if email:
            rows = conn.execute(
                "SELECT * FROM audit_log WHERE email = ? ORDER BY id DESC LIMIT ?",
                (email, limit),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(row) for row in rows]


def add_finance(company_id: int, year: int, revenue: float | None, profit: float | None,
                source: str = "", url: str = "", note: str = "") -> None:
    """Финансовый показатель компании по году (только из реального источника)."""
    with connect() as conn:
        conn.execute(
            "INSERT INTO company_finances (company_id, year, revenue, profit, source, url, note, created_at)"
            " VALUES (?,?,?,?,?,?,?,datetime('now'))"
            " ON CONFLICT(company_id, year, source) DO UPDATE SET"
            " revenue=excluded.revenue, profit=excluded.profit, url=excluded.url, note=excluded.note",
            (int(company_id), int(year), revenue, profit, source or "", url or "", note or ""),
        )


def list_finances(company_id: int) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM company_finances WHERE company_id = ? ORDER BY year", (int(company_id),)
        ).fetchall()
    return [dict(row) for row in rows]


def add_person_channel(person_id: int, kind: str, value: str, source_kind: str = "",
                       source_url: str = "", source_value: str = "", is_valid: int = 0,
                       guessed: int = 0, strength: int = 1, check_note: str = "") -> None:
    """Добавить найденный канал человеку (например, профиль из Maigret)."""
    with connect() as conn:
        conn.execute(
            "INSERT INTO channels (person_id, kind, value, source_kind, source_url,"
            " source_value, is_valid, guessed, strength, check_note, found_at, last_checked_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,datetime('now'),datetime('now'))",
            (int(person_id), kind, value, source_kind, source_url, source_value,
             1 if is_valid else 0, 1 if guessed else 0, strength, check_note or ""),
        )
