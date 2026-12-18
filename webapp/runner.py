"""Живой прогон: hh → профиль работодателя → пайплайн резолва → SQLite.

Запускается в фоновом потоке, чтобы браузер не ждал две минуты в одном запросе.
Прогресс пишется в runs.note — фронтенд его опрашивает.
"""
from __future__ import annotations

import logging
import sys
import threading
import time
import traceback
from datetime import date
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(HERE))

from leadgen.hh import (  # noqa: E402
    AREA_MOSCOW,
    AREA_RUSSIA,
    EmployerProfile,
    HhError,
    employer_profile,
    enrich_with_totals,
    hiring_signals,
)
from urllib.parse import urlparse  # noqa: E402
from leadgen.browser import close as close_browser  # noqa: E402
from leadgen import tenders  # noqa: E402
from leadgen.companies import filter_by_query, load_list  # noqa: E402
from leadgen import discovery  # noqa: E402
from leadgen import rmsp  # noqa: E402
from leadgen import fns  # noqa: E402
from leadgen.regions import code_of as region_code_of  # noqa: E402
from leadgen.orchestrator import build_plan  # noqa: E402
from leadgen.verdicts import apply_to_resolution  # noqa: E402
from leadgen.resolve import build_resolution  # noqa: E402
from leadgen.pipeline import Pipeline, load_config  # noqa: E402
from leadgen.models import Company  # noqa: E402

# Один прогон за раз: браузер общий на процесс, а Playwright синхронного API
# привязан к потоку, который его создал. Подробности — в start_in_background.
_RUN_LOCK = threading.Lock()


class RunBusy(RuntimeError):
    """Прогон уже идёт. Второй запуск отклоняется, а не ломает первый."""

from store import (  # noqa: E402
    add_company,
    add_news_publication,
    add_person,
    apply_verdicts_to_company,
    cancel_run_jobs,
    clone_company,
    connect,
    count_base_companies,
    create_job,
    create_run,
    find_reusable,
    finish_job,
    finish_run,
    get_verdicts,
    list_base_companies,
    run_cancelled,
    start_job,
)

log = logging.getLogger(__name__)

AREAS = {"ru": AREA_RUSSIA, "msk": AREA_MOSCOW}
STRENGTH_RANK = {
    "hot": 6,
    "warm": 5,
    "unverified": 5,
    "weak": 3,
    "micro": 2,
    "enterprise": 1,
    "agency": 0,
    "?": 0,
}


def progress(run_id: int, text: str) -> None:
    with connect() as conn:
        conn.execute("UPDATE runs SET note = ? WHERE id = ?", (text, run_id))
    log.info("[run %s] %s", run_id, text)



def _source_channels(signal) -> list:
    """Исходные телефоны и почты из загруженной базы — как каналы компании.

    Раньше терялись при импорте: CSV читал только name/site/inn/city/segment,
    и выгрузка из Контура с готовыми номерами не попадала в обработку.
    Формат проверяется здесь же; принадлежность — уже в пайплайне.
    """
    import re as _re

    from leadgen.models import Channel

    out = []
    for raw in getattr(signal, "phones", []) or []:
        value = (raw or "").strip()
        if not value:
            continue
        digits = _re.sub(r"\D", "", value)
        valid = 10 <= len(digits) <= 11
        out.append(Channel(
            kind="phone", value=value, source_kind="import", source_url="",
            is_valid=valid, guessed=False, strength=1,
            check_note="исходные данные из загруженной базы" + ("" if valid else "; формат не распознан"),
        ))
    for raw in getattr(signal, "emails", []) or []:
        value = (raw or "").strip()
        if not value:
            continue
        valid = bool(_re.match(r"^[^@\s]+@[^@\s]+\.[A-Za-zА-Яа-я]{2,}$", value))
        out.append(Channel(
            kind="email", value=value, source_kind="import", source_url="",
            is_valid=valid, guessed=False, strength=1,
            check_note="исходные данные из загруженной базы" + ("" if valid else "; формат не распознан"),
        ))
    return out



def _reverse_lookup(resolution, signal) -> None:
    """Обратный поиск по исходным контактам: телефон → Telegram, почта → ФИО.

    Только для человека, найденного в компании. Результат — гипотеза
    (guessed=True), а не подтверждённый канал: тёзки и совпадения бывают.
    """
    person = getattr(resolution, "person", None)
    if person is None:
        return
    from leadgen import reverse
    from leadgen.models import Channel

    for email in getattr(signal, "emails", []) or []:
        if reverse.email_owner(email, [person.full_name]):
            person.channels.append(Channel(
                kind="email", value=email, source_kind="reverse_email", source_url="",
                is_valid=True, guessed=True, strength=1,
                check_note="почта из базы: локальная часть совпадает с ФИО (вероятно)",
            ))

    phones = [p for p in (getattr(signal, "phones", []) or []) if p][:3]
    if not phones:
        return
    found = reverse.lookup_phones(phones)
    for number, info in (found or {}).items():
        title = (info or {}).get("title") or ""
        if not title or not reverse.name_matches(person.full_name, title):
            continue
        username = (info or {}).get("username") or ""
        person.channels.append(Channel(
            kind="telegram", value=("@" + username) if username else title,
            source_kind="reverse_phone", source_url="", source_value=number,
            is_valid=True, guessed=True, strength=2,
            check_note="номер из базы → аккаунт Telegram; ФИО совпало (вероятно)",
        ))


def _enrich_news(run_id: int, cfg: dict) -> int:
    """Новости: публикации о компании + повод «новость».

    Ищем по всем компаниям прогона (не только без повода): публикации
    складываются в news_publications, а повод ставится только тем, у кого
    другого повода нет — закупка и вакансия сильнее новости.
    """
    if not (cfg.get("sources") or {}).get("news", True):
        return 0
    try:
        from leadgen import news as news_mod
        from leadgen import news_ai
        from leadgen import news_sources

        searcher = lambda q, limit=5: news_sources.search_all(q, limit, cfg)

        with connect() as conn:
            rows = conn.execute(
                "SELECT id, name, inn, domain, trigger_type FROM companies WHERE run_id = ?",
                (run_id,),
            ).fetchall()
        if not rows:
            return 0
        progress(run_id, f"Новости: проверяю {len(rows)} компаний…")
        found = 0
        publications = 0
        for row in rows:
            items = news_mod.find_publications(
                row["name"] or "", row["inn"] or "", row["domain"] or "",
                searcher=searcher, today=date.today(),
            )
            if not items:
                continue
            for item in items:
                ai = news_ai.analyze(item, row["name"] or "", cfg)
                add_news_publication(
                    row["id"], run_id, item["title"], item["url"],
                    source="news", snippet=item.get("description", ""),
                    published_at=item.get("date", ""),
                    event_type=(ai or {}).get("event_type", ""),
                    relevance=(ai or {}).get("relevant"),
                    analyzed=1 if ai else 0,
                )
                publications += 1
            if (row["trigger_type"] or "") == "":
                first = items[0]
                with connect() as conn:
                    conn.execute(
                        "UPDATE companies SET trigger_type = 'news', trigger_date = ?,"
                        " trigger_url = ?, trigger_title = ? WHERE id = ?",
                        (first.get("date") or "", first["url"], first["title"], row["id"]),
                    )
                found += 1
        if found or publications:
            progress(run_id, f"Новости: поводов {found}, публикаций {publications}")
        return found
    except Exception as exc:  # noqa: BLE001 — добавка не должна ронять прогон
        log.warning("новости не сработали: %s", exc)
        return 0


def _enrich_socials(run_id: int, cfg: dict) -> int:
    """Соцсети через Maigret на немецком сервере (ОК, Instagram, Threads и др.).

    Только если провайдер включён и доступен мост. Результат — гипотеза
    (guessed=True): профиль найден, но принадлежность человеку не подтверждена.
    """
    mg_cfg = (cfg.get("maigret") or {})
    if not mg_cfg.get("enabled"):
        return 0
    try:
        from leadgen import maigret

        available, why = maigret.available(cfg)
        if not available:
            log.info("Maigret пропущен: %s", why)
            return 0
        with connect() as conn:
            people = conn.execute(
                "SELECT p.id, p.full_name FROM people p JOIN companies c ON c.id = p.company_id"
                " WHERE c.run_id = ? AND p.full_name != '' ORDER BY p.score DESC LIMIT ?",
                (run_id, int(mg_cfg.get("max_people_per_run", 20))),
            ).fetchall()
        if not people:
            return 0
        progress(run_id, f"Соцсети (Maigret): проверяю {len(people)} человек…")
        added = 0
        for person in people:
            found = maigret.search(person["full_name"], cfg)
            for site, urls in (found or {}).items():
                for url in (urls or [])[:2]:
                    from store import add_person_channel

                    add_person_channel(
                        person["id"], kind=site, value=url, source_kind="maigret",
                        source_url=url, source_value=person["full_name"],
                        is_valid=0, guessed=1, strength=1,
                        check_note="Maigret (немецкий сервер): открытый профиль, принадлежность не подтверждена",
                    )
                    added += 1
        if added:
            progress(run_id, f"Соцсети (Maigret): найдено профилей {added}")
        return added
    except Exception as exc:  # noqa: BLE001 — добавка не должна ронять прогон
        log.warning("Maigret не сработал: %s", exc)
        return 0


def _enrich_activity(run_id: int, cfg: dict) -> int:
    """hh-маркер активности: короткая сводка «что происходит в компании».

    hh — не источник поиска, а индикатор: нанимает или нет, какие роли ищет.
    Для компаний с hh-поводом сводка собирается из уже известных вакансий,
    для остальных — поиском компании на hh по названию.
    """
    if not (cfg.get("sources") or {}).get("activity", True):
        return 0
    try:
        from leadgen import activity as activity_mod

        with connect() as conn:
            rows = conn.execute(
                "SELECT id, name, trigger_type, trigger_vacancies, roles"
                " FROM companies WHERE run_id = ? AND coalesce(activity, '') = ''",
                (run_id,),
            ).fetchall()
        if not rows:
            return 0
        progress(run_id, f"Маркер активности hh: {len(rows)} компаний…")
        updated = 0
        for row in rows:
            info = None
            if (row["trigger_type"] or "") == "hh" and row["trigger_vacancies"]:
                roles = [r.strip() for r in (row["roles"] or "").split(";") if r.strip()][:4]
                info = {
                    "company": row["name"],
                    "vacancies": row["trigger_vacancies"],
                    "roles": roles,
                }
            else:
                info = activity_mod.hh_activity(row["name"] or "")
            text = activity_mod.summary(info, cfg)
            with connect() as conn:
                conn.execute(
                    "UPDATE companies SET activity = ?, activity_date = date('now') WHERE id = ?",
                    (text, row["id"]),
                )
            updated += 1
        return updated
    except Exception as exc:  # noqa: BLE001 — добавка не должна ронять прогон
        log.warning("маркер активности не сработал: %s", exc)
        return 0


def _enrich_whatsapp(run_id: int, cfg: dict) -> int:
    """Проверить мобильные номера прогона в WhatsApp и дописать канал.

    Отдельным шагом в конце: проверка идёт через браузер на golubot, это
    секунды на номер, и делать её на каждую карточку по ходу — значит
    растянуть прогон на часы. Один заход на весь прогон, с кэшем.

    Два уровня, как и с Telegram: телефоны людей и телефоны компаний. На
    уровне компании мобильный номер из карточки — часто личный номер
    директора, и WhatsApp на нём такой же прямой контакт.
    """
    if not (cfg.get("sources") or {}).get("whatsapp", True):
        return 0
    try:
        from leadgen import phones, whatsapp

        ready, why = whatsapp.available()
        if not ready:
            log.info("WhatsApp пропущен: %s", why)
            return 0

        with connect() as conn:
            person_rows = conn.execute(
                "SELECT p.id AS owner_id, ch.value AS phone"
                " FROM people p"
                " JOIN companies c ON c.id = p.company_id"
                " JOIN channels ch ON ch.person_id = p.id AND ch.kind = 'phone'"
                " WHERE c.run_id = ?"
                "   AND NOT EXISTS (SELECT 1 FROM channels w"
                "                   WHERE w.person_id = p.id AND w.kind = 'whatsapp')",
                (run_id,),
            ).fetchall()
            company_rows = conn.execute(
                "SELECT cc.company_id AS owner_id, cc.value AS phone"
                " FROM company_channels cc"
                " JOIN companies c ON c.id = cc.company_id"
                " WHERE c.run_id = ? AND cc.kind = 'phone'"
                "   AND NOT EXISTS (SELECT 1 FROM company_channels w"
                "                   WHERE w.company_id = cc.company_id AND w.kind = 'whatsapp')",
                (run_id,),
            ).fetchall()

        person_targets: list[tuple[int, str]] = []
        company_targets: list[tuple[int, str]] = []
        seen: set[tuple[str, int, str]] = set()
        for scope, rows, bucket in (
            ("person", person_rows, person_targets),
            ("company", company_rows, company_targets),
        ):
            for row in rows:
                value = phones.normalize_any(row["phone"] or "")
                if not value or not phones.is_mobile(value):
                    continue
                key = (scope, int(row["owner_id"]), value)
                if key in seen:
                    continue
                seen.add(key)
                bucket.append((int(row["owner_id"]), value))

        if not person_targets and not company_targets:
            return 0

        progress(
            run_id,
            f"Проверяю мобильные номера в WhatsApp: {len(person_targets) + len(company_targets)}…",
        )
        found = whatsapp.check(
            [n for _, n in person_targets] + [n for _, n in company_targets]
        )
        added = 0
        with connect() as conn:
            for person_id, number in person_targets:
                info = found.get(number)
                if not info or not info.get("exists"):
                    continue
                conn.execute(
                    "INSERT INTO channels (person_id, kind, value, source_kind, source_url,"
                    " is_valid, guessed, strength, check_note, found_at, last_checked_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,datetime('now'),datetime('now'))",
                    (person_id, "whatsapp", number, "whatsapp",
                     f"https://wa.me/{number}", 1, 0, 2,
                     "номер зарегистрирован в WhatsApp"),
                )
                added += 1
            for company_id, number in company_targets:
                info = found.get(number)
                if not info or not info.get("exists"):
                    continue
                conn.execute(
                    "INSERT INTO company_channels (company_id, kind, value, source_kind,"
                    " source_url, is_valid, strength, check_note, found_at, last_checked_at)"
                    " VALUES (?,?,?,?,?,?,?,?,datetime('now'),datetime('now'))",
                    (company_id, "whatsapp", number, "whatsapp",
                     f"https://wa.me/{number}", 1, 2,
                     "номер зарегистрирован в WhatsApp"),
                )
                added += 1
        if added:
            progress(run_id, f"WhatsApp: найдено {added} номеров")
        return added
    except Exception as exc:  # noqa: BLE001 — добавка не должна ронять прогон
        log.warning("WhatsApp не сработал: %s", exc)
        return 0


def _enrich_telegram(run_id: int, prepared: list[tuple], cfg: dict) -> int:
    """Добрать Telegram по мобильным номерам всего прогона разом.

    Один заход на прогон, а не запрос на карточку: `resolvePhone` требует
    подключения к Telegram, и сорок подключений подряд — это ровно то
    поведение, за которое аккаунт ограничивают. Кэш внутри `tg_phones`
    добивает остальное: номер, проверенный вчера, сегодня не спрашивается.

    Ошибка здесь не должна ронять прогон: контакт из извещения уже есть,
    телеграм — добавка.
    """
    if not (cfg.get("sources") or {}).get("userbot", True):
        progress(run_id, "Telegram по номерам: источник выключен в конфиге")
        return 0
    try:
        from leadgen import telegram_userbot, tg_phones

        ready, why = telegram_userbot.available()
        if not ready:
            progress(run_id, f"Telegram по номерам пропущен: {why}")
            return 0
        progress(
            run_id,
            f"Проверяю мобильные номера в Telegram: {len(prepared)} карточек…",
        )
        added = tg_phones.enrich([resolution for _, resolution in prepared])
    except Exception as exc:  # noqa: BLE001 — добавка не должна ронять прогон
        log.warning("Telegram по номерам не сработал: %s", exc)
        return 0
    if added:
        progress(run_id, f"Telegram по номеру: найдено профилей {added}")
    return added


def collect(
    run_id: int,
    query: str,
    area: str = "msk",
    pages: int = 3,
    min_strength: str = "warm",
    limit: int = 12,
    depth: int = 40,
    mode: str = "auto",
    source: str = "",
    region: str = "",
    city: str = "",
    list_file: str = "",
) -> None:
    """Полный прогон. Ошибки не пробрасываются — они пишутся в статус прогона.

    mode:
      auto    — как настроено в конфиге (сбор + переиспользование базы);
      base    — только выдача из накопленной базы, без единого внешнего вызова;
      collect — собрать заново, игнорируя базу (проверка самого сбора).
    """
    try:
        cfg = load_config()
        # Сколько дней карточка считается свежей. 0 — выключить переиспользование
        # и всегда собирать заново (нужно, когда проверяем сам сбор).
        base_cfg = cfg.get("base") or {}
        reuse_ttl = int(base_cfg.get("ttl_days", 14)) if base_cfg.get("enabled", True) else 0
        if mode == "collect":
            reuse_ttl = 0
        # Откуда берутся компании. Выбор источника это не ветка кода, а план:
        # он знает, что реально доступно, и называет причину, если нет. Иначе
        # выбранный «Из базы» на пустой базе и выбранные закупки без файла
        # выглядели одинаково: прогон падал уже внутри ветки.
        base_count = count_base_companies()
        plan = build_plan(
            cfg,
            query=query,
            region=region,
            city=city,
            chosen=source,
            base=BASE,
            base_ready=base_count > 0,
            base_count=base_count,
        )
        if not plan.steps:
            finish_run(run_id, "error", plan.error or "нечего опрашивать")
            return
        # Пока исполняется первый шаг плана. Список шагов нужен затем, чтобы
        # добавить второй источник без переписывания веток.
        source = plan.primary
        progress(run_id, plan.summary())

        # «Показать из базы»: ни hh, ни сайтов, ни Telegram. Ровно тот случай,
        # когда десять клиентов просят одно и то же — все получают один список.
        if mode == "base" or source == "base":
            rows = list_base_companies(limit=limit, query=query)
            if not rows:
                finish_run(
                    run_id,
                    "error",
                    "в базе нет компаний под этот запрос — сначала собери "
                    "(кнопка «Собрать» или signals: list)",
                )
                return
            progress(run_id, f"Из базы: {len(rows)} компаний. Ничего не опрашиваю…")
            manual = get_verdicts()
            for index, row in enumerate(rows, start=1):
                note = f"из базы: проверено {row['age_text']}"
                company_id = clone_company(row["id"], run_id, None, note=note)
                apply_verdicts_to_company(company_id, manual)
                progress(
                    run_id,
                    f"[{index}/{len(rows)}] {row['name']}: из базы, {row['age_text']}",
                )
            _enrich_news(run_id, cfg)
            _enrich_activity(run_id, cfg)
            _enrich_whatsapp(run_id, cfg)
            finish_run(run_id, "done", f"из базы: {len(rows)}, собрано заново: 0")
            return

        # Откуда пришел пул. Нужно для итоговой строки: «ФНС» и «реестр МСП»
        # это разные источники с разными возможностями, и путать их нельзя.
        registry_label = "реестр"
        # Что источник не смог. Реестр не умеет фильтровать по региону, ФНС
        # упирается в капчу по IP. Оба факта должны попасть в итог, иначе
        # человек решит, что территория соблюдена.
        registry_note = ""

        if source == "list":
            # Загруженный клиентом список важнее файла из конфига: человек
            # пришёл со своей базой, и искать надо в ней.
            csv_path = list_file or (cfg.get("sources") or {}).get("company_list") or "data/companies.csv"
            pairs = load_list(csv_path)
            if not pairs:
                finish_run(run_id, "error", f"список компаний пуст или не найден: {csv_path}")
                return
            # Запрос применяется и к списку. Пока он не применялся, «логистика»
            # с источником «Список компаний» отдавала первые строки файла, где
            # лежат дизайн-студии: в подписи прогона одно, в таблице другое.
            matched = filter_by_query(pairs, query)
            if not matched:
                finish_run(
                    run_id,
                    "error",
                    f"в списке нет компаний под запрос «{query}»: в файле {len(pairs)} строк, "
                    "ни одна не подходит по названию, отрасли или городу. "
                    "Список это готовый файл, он не ищет в вебе. "
                    "Очистите поле ниши, чтобы увидеть файл целиком.",
                )
                return
            progress(run_id, f"Список компаний: {len(matched)} из {len(pairs)}. Резолв…")
            picked = matched[:limit]
        elif source == "tenders":
            # Закупки ЕИС. Сбор идет отдельной командой на машине с доступом к
            # порталу: с датацентрового адреса он не отвечает даже на TCP.
            # Здесь только чтение готового файла и сборка карточек.
            path = (cfg.get("sources") or {}).get("tenders_file") or "data/tenders.json"
            target = Path(path)
            notices = tenders.load(target if target.is_absolute() else BASE / target)
            if not notices:
                finish_run(
                    run_id,
                    "error",
                    f"нет собранных закупок: {path}. Сначала python tenders_fetch.py --query ...",
                )
                return
            # Ниша из строки поиска: «клининг» показывает заказчиков клининга,
            # а не всю базу. Пустой запрос — все ниши.
            wanted = (query or "").strip().lower()
            if wanted:
                picked_notices = [
                    n for n in notices
                    if wanted in (n.niche or "").lower() or wanted in (n.subject or "").lower()
                ]
                if not picked_notices:
                    # «строительство» и «строительные материалы» это одна тема,
                    # но разные строки. Сравнение по корню спасает от отказа,
                    # который человек читает как «система не умеет строительство».
                    stem = wanted[:7] if len(wanted) > 7 else wanted
                    picked_notices = [
                        n for n in notices
                        if stem in (n.niche or "").lower() or stem in (n.subject or "").lower()
                    ]
                if not picked_notices:
                    niches = sorted({n.niche for n in notices if n.niche})
                    finish_run(
                        run_id,
                        "error",
                        f"в закупках нет ниши «{query}». Есть: {', '.join(niches)}. "
                        "Закупки ищут только по собранным извещениям, это 112 штук. "
                        "Для любой другой отрасли выберите источник «Реестр ФНС»: "
                        "он ищет по виду деятельности и региону",
                    )
                    return
                notices = picked_notices
            unique = tenders.unique_customers(notices)
            # Территория. Сначала точные регион и город из формы, потом грубый
            # выбор hh. Раньше «Москва» применялась только к поиску вакансий, а
            # закупки шли всей страной, и первая строка была из Дагестана.
            # Молча подменять выбор всей страной нельзя: тогда фильтр врёт.
            if region:
                unique = [n for n in unique if n.region == region]
            if city:
                unique = [n for n in unique if n.city == city]
            if not region and not city and area == "msk":
                unique = [
                    n for n in unique
                    if (n.region or "").startswith(("Москва", "Московская"))
                ]
            if not unique:
                where = city or region or ("Москва и область" if area == "msk" else "выбранный регион")
                regions = sorted({n.region for n in notices if n.region})
                finish_run(
                    run_id,
                    "error",
                    f"в собранных закупках нет заказчиков: {where}. "
                    f"Регионы в файле: {', '.join(regions[:8])}. "
                    "Уберите регион в строке поиска, чтобы увидеть все",
                )
                return
            signals = tenders.to_signals(unique)[:limit]
            progress(
                run_id,
                f"Закупки: {len(signals)} заказчиков из {len(notices)} извещений. "
                "Сайты не обхожу, контакт уже в извещении…",
            )
            manual = get_verdicts()
            # Сначала собираем все карточки, потом один раз идём в Telegram.
            # Раньше резолв вызывался только из пайплайна, а закупки шли мимо
            # него: 649 телефонов из извещений до проверки не доходили вообще.
            prepared: list[tuple] = []
            for signal in signals:
                resolution = tenders.build_resolution(signal.notice, cfg)
                apply_to_resolution(resolution, manual, cfg)
                prepared.append((signal, resolution))

            _enrich_telegram(run_id, prepared, cfg)

            for index, (signal, resolution) in enumerate(prepared, start=1):
                notice = signal.notice
                company_id = add_company(
                    run_id,
                    signal,
                    None,
                    egrul_note=f"заказчик из извещения {notice.reg_number}",
                    company_channels=resolution.company_channels,
                )
                if resolution.person is not None:
                    add_person(company_id, resolution.person, resolution)
                contact = notice.contact_person or "без ФИО"
                progress(
                    run_id,
                    f"[{index}/{len(signals)}] {signal.company[:40]}: {contact}, "
                    f"{resolution.verdict}",
                )
            finish_run(
                run_id,
                "done",
                f"закупки: {len(signals)} заказчиков, извещений в файле: {len(notices)}",
            )
            return

        elif source == "msp":
            # Пул компаний из официальных данных ФНС, два прохода. Прозрачный
            # бизнес умеет фильтровать по субъекту и по ОКВЭД и листать
            # страницы: по Свердловской области и ОКВЭД 81.21 он отдает 183
            # компании. Реестр МСП отдает только первые 10 записей по строке
            # запроса и регион игнорирует, на «клининг» по Екатеринбургу
            # присылал Майкоп. Поэтому основной источник первый, а реестр
            # остается запасным на случай, если сервис не ответит.
            niche = (query or "").strip()
            if not niche:
                finish_run(
                    run_id,
                    "error",
                    "для поиска в реестре нужна ниша или вид деятельности",
                )
                return
            region_code = region_code_of(region)
            okveds = rmsp.okved_for(niche)
            progress(
                run_id,
                f"ФНС: ниша «{niche}», субъект: {region or 'не ограничен'}, "
                f"ОКВЭД: {', '.join(okveds) or 'поиск по названию'}",
            )
            found = fns.search_all(
                region_code=region_code,
                okveds=okveds,
                query="" if okveds else niche,
                limit=limit,
            )
            if found.companies:
                picked = fns.to_pairs(found)
                total_note = (
                    f" из {found.total} по этому ОКВЭД" if found.total > len(found.companies) else ""
                )
                progress(
                    run_id,
                    f"ФНС: {len(found.companies)} компаний{total_note}. "
                    "Сайты не обхожу, контакты ищу по ИНН",
                )
                registry_label = "ФНС"
                # Собрали не все страницы: сервис включил капчу по IP. Пусть
                # это будет видно, а не выглядит как «компаний больше нет».
                if found.notes:
                    registry_note = " ".join(found.notes)
            else:
                progress(run_id, "ФНС не ответил, беру реестр МСП")
                niche_queries = rmsp.queries_for_niche(niche)
                fallback = rmsp.discover(
                    niche_queries,
                    limit=limit,
                    region_code=region_code,
                    city=city,
                )
                if not fallback.companies:
                    finish_run(
                        run_id,
                        "error",
                        "; ".join(found.notes + fallback.notes)
                        or "в реестре ничего не нашлось",
                    )
                    return
                picked = rmsp.to_pairs(fallback)
                progress(
                    run_id,
                    f"Реестр: {len(fallback.companies)} компаний. Сайты не обхожу, "
                    "контакты ищу по ИНН",
                )
                registry_label = "реестр МСП"
                # Реестр не умеет фильтровать по региону. Если он этого не
                # сделал, человек должен увидеть это в итоге, а не догадаться
                # по городам в карточках.
                registry_note = " ".join(fallback.notes)

        elif source == "web":
            # Поиск компаний по нише и территории. Единственный источник,
            # который находит пул, а не разбирает готовый файл. Домен из
            # выдачи это кандидат: дальше его ждет обычный пайплайн, и если
            # сайт не открылся, в карточке будет причина, а не пустая строка.
            base_query = (query or "").strip()
            if not base_query:
                finish_run(
                    run_id,
                    "error",
                    "для поиска компаний нужен запрос: ниша, отрасль или описание продукта",
                )
                return
            where = city or region
            search_query = f"{base_query} {where}".strip()
            progress(run_id, f"Ищу компании в вебе: {search_query}")
            result = discovery.discover(
                [search_query],
                limit=limit,
                per_query=max(8, limit),
            )
            if not result.candidates:
                finish_run(
                    run_id,
                    "error",
                    "; ".join(result.notes) or "поиск не дал ни одной компании",
                )
                return
            progress(
                run_id,
                f"Найдено сайтов: {len(result.candidates)}, отсеяно ссылок: "
                f"{len(result.rejected)}. Обхожу сайты…",
            )
            picked = discovery.to_pairs(result)

        else:
            progress(run_id, "Ищу вакансии на hh.ru…")
            signals = hiring_signals(query, area=AREAS.get(area, AREA_MOSCOW), pages=pages)
            if not signals:
                finish_run(run_id, "error", "hh ничего не вернул по этому запросу")
                return

            # Общий найм досчитывается только у верхушки: каждый запрос —
            # это отдельный вызов hh с паузой. Но если человек попросил 100
            # компаний, а верхушка осталась 40, после порога силы он получит
            # 54 и вопрос «а где остальные». Поэтому глубина не меньше лимита.
            depth = max(depth, limit)
            progress(run_id, f"Найдено компаний: {len(signals)}. Считаю общий найм…")
            signals = enrich_with_totals(signals, top_n=depth)

            floor = STRENGTH_RANK.get(min_strength, 5)
            picked = [(s, None) for s in signals if STRENGTH_RANK.get(s.strength, 0) >= floor][:limit]
            if not picked:
                finish_run(
                    run_id,
                    "error",
                    f"ни одна компания не дотянула до сигнала «{min_strength}»",
                )
                return

        pipeline = Pipeline(cfg)

        # Сколько компаний взяли из базы, а сколько собрали заново. Без этих
        # двух чисел нельзя ответить на вопрос «а зачем мы вообще гоняем».
        reused_total = 0
        fresh_total = 0
        # Сколько карточек записано всего и сколько из них с человеком. Итог
        # «из базы 0, собрано заново 0» на реестре МСП врал: карточки есть, но
        # контактов в них нет, и старый счетчик их не видел.
        saved_total = 0
        people_total = 0
        # Сколько карточек получили телефон. Это главная цифра прогона: без
        # номера строка не лид, и «нашлось 20 компаний» без неё читается как
        # обещание, которого нет.
        phones_total = 0

        # Каждая компания — отдельное задание очереди: видно, что в работе,
        # что упало, сколько попыток и с какой ошибкой.
        job_ids: list[int] = []
        for signal, profile in picked:
            job_ids.append(create_job(run_id, getattr(signal, "company", "") or getattr(profile, "name", "")))

        counters = {"phones": 0, "saved": 0, "people": 0, "fresh": 0, "reused": 0}
        total = len(picked)
        _worker_tls = threading.local()

        def _worker_pipeline() -> "Pipeline":
            # Синхронный пайплайн хранит состояние последней компании
            # (last_party, site_note…), поэтому при параллельных воркерах
            # у каждого потока свой экземпляр.
            pl = getattr(_worker_tls, "pipeline", None)
            if pl is None:
                pl = Pipeline(cfg)
                _worker_tls.pipeline = pl
            return pl

        def _process_one(index: int, signal, profile, job_id: int) -> None:
            pl = _worker_pipeline()
            progress(
                run_id,
                f"[{index}/{total}] {signal.company}: профиль и резолв…",
            )
            if profile is None and getattr(signal, "employer_id", ""):
                # Только если профиль вообще может быть: у компании из реестра
                # ФНС нет employer_id, и запрос уходил на пустой адрес hh,
                # тратя по несколько секунд на каждую из сотни компаний.
                profile = employer_profile(signal.employer_id)

            if (not profile or not profile.domain) and (cfg.get("sources") or {}).get("site_search", True):
                # У компании из реестра ФНС домена нет. Пробуем найти сайт
                # поиском (Firecrawl) и проверить сходство: если сайт найден —
                # идём обычным путём, с обходом сайта и контактами.
                found_site = None
                try:
                    from leadgen import sitesearch

                    found_site = sitesearch.find_site(
                        (profile.name if profile else signal.company) or "",
                        getattr(signal, "inn", "") or "",
                    )
                except Exception as exc:  # noqa: BLE001 — поиск не должен ронять прогон
                    log.warning("поиск сайта не сработал: %s", exc)
                if found_site:
                    host = urlparse(found_site["site"]).hostname or ""
                    if profile is None:
                        profile = EmployerProfile(
                            employer_id="",
                            name=signal.company,
                            domain=host,
                            site_url=found_site["site"],
                            industries=(
                                [getattr(signal, "segment", "")]
                                if getattr(signal, "segment", "") else []
                            ),
                        )
                    else:
                        profile.domain = host
                        profile.site_url = found_site["site"]
                    progress(
                        run_id,
                        f"[{index}/{total}] {signal.company}: сайт найден "
                        f"(сходство {found_site['score']:.0%}) — обхожу",
                    )

            if not profile or not profile.domain:
                # Компания без сайта: у реестра ФНС домена нет вовсе. Но ЕГРЮЛ
                # работает по ИНН, а ИНН здесь настоящий, поэтому директора
                # можно получить и без сайта. Обход сайта, соцсети и Telegram
                # при этом пропускаются: искать там нечего, а запросы платные.
                company = Company(
                    name=(profile.name if profile else signal.company),
                    inn=getattr(signal, "inn", ""),
                    segment=(
                        profile.industries[0]
                        if profile and profile.industries
                        else getattr(signal, "segment", "")
                    ),
                    city=getattr(signal, "area", ""),
                )
                people: list = []
                if company.inn:
                    people = pl.egrul.lookup(company)
                # Сайта нет, значит телефона с сайта тоже нет. У компании из
                # реестра это единственный шанс получить номер: без него в
                # карточке нечего показывать, кроме названия.
                contact_channels = _source_channels(signal) + pl.companium_channels(company, [])
                if any(channel.kind == "phone" for channel in contact_channels):
                    counters["phones"] += 1
                company_id = add_company(
                    run_id,
                    signal,
                    profile,
                    party=pl.egrul.last_party,
                    egrul_note=pl.egrul.last_note or pl.companium_note,
                    company_channels=contact_channels,
                )
                counters["saved"] += 1
                if people:
                    resolution = build_resolution(company, people, cfg)
                    if (cfg.get("sources") or {}).get("reverse_lookup", True):
                        _reverse_lookup(resolution, signal)
                    apply_to_resolution(resolution, get_verdicts(), cfg)
                    for person in [p for p in (resolution.person,) if p is not None]:
                        add_person(company_id, person, resolution)
                    counters["people"] += 1
                finish_job(job_id, "done")
                return

            company = Company(
                name=profile.name or signal.company,
                site=profile.domain,
                segment=(profile.industries[0] if profile.industries else ""),
                city=signal.area,
            )

            # Сначала смотрим в базу. Если эту компанию уже разбирали недавно,
            # второй раз обходить её сайт и дёргать Telegram бессмысленно:
            # контакты те же, а запросы к аккаунту не бесплатные.
            if reuse_ttl > 0:
                known = find_reusable(company.site, company.name, reuse_ttl)
                if known:
                    note = f"из базы: проверено {known['age_text']} (прогон #{known['run_id']})"
                    company_id = clone_company(known["company_id"], run_id, signal, note=note)
                    # Решения могли появиться после того прогона — копия должна
                    # их учитывать, иначе снятый канал вернётся через базу.
                    apply_verdicts_to_company(company_id, get_verdicts())
                    counters["reused"] += 1
                    counters["saved"] += 1
                    progress(
                        run_id,
                        f"[{index}/{total}] {signal.company}: из базы, "
                        f"проверено {known['age_text']}",
                    )
                    finish_job(job_id, "done")
                    return

            resolution = None
            last_error: Exception | None = None
            for attempt in range(1, 3):
                try:
                    resolution = pl.process(company)
                    break
                except Exception as exc:  # noqa: BLE001 — одна компания не должна ронять прогон
                    last_error = exc
                    log.warning("сбой пайплайна на %s (попытка %d): %s", company.name, attempt, exc)
                    if attempt < 2:
                        time.sleep(2 ** attempt)  # экспоненциальный backoff
            if resolution is None:
                log.exception("сбой пайплайна на %s", company.name)
                # Сбой должен быть виден в карточке, а не выглядеть как
                # «контактов нет»: иначе пустая строка врёт о причине.
                add_company(
                    run_id,
                    signal,
                    profile,
                    egrul_note=f"сбой пайплайна: {type(last_error).__name__}: {str(last_error)[:180]}",
                )
                finish_job(job_id, "error", f"{type(last_error).__name__}: {str(last_error)[:180]}")
                return

            counters["fresh"] += 1
            counters["saved"] += 1

            # Ручные решения человека сильнее автоматики: «не тот» убираем,
            # «тот» поднимаем до подтверждённого. Без этого тёзки всплывали
            # бы в каждом прогоне, и разметку пришлось бы делать заново.
            apply_to_resolution(resolution, get_verdicts(), cfg)

            # company.inn заполняется обходом сайта, поэтому читаем его
            # после process, а не до.
            party = pl.egrul.last_party
            # Причина «нет телефона» должна быть видна в карточке: иначе
            # пустой контакт читается как небрежность сбора.
            note = " ".join(
                part for part in (pl.site_note, pl.egrul.last_note, pl.companium_note) if part
            )
            source_channels = _source_channels(signal)
            if source_channels:
                resolution.company_channels = list(resolution.company_channels or []) + source_channels
                if (cfg.get("sources") or {}).get("reverse_lookup", True):
                    _reverse_lookup(resolution, signal)
            company_id = add_company(
                run_id,
                signal,
                profile,
                party=party,
                egrul_note=note,
                company_channels=resolution.company_channels,
            )

            people = [p for p in (resolution.person,) if p is not None]
            for person in people:
                add_person(company_id, person, resolution)
            counters["people"] += len(people)
            finish_job(job_id, "done")

        workers = int(((cfg.get("limits") or {}).get("workers") or 1))
        if workers <= 1:
            for index, (signal, profile) in enumerate(picked, start=1):
                if run_cancelled(run_id):
                    cancel_run_jobs(run_id)
                    finish_run(run_id, "cancelled", f"остановлен пользователем на {index}/{total}")
                    return
                job_id = job_ids[index - 1]
                start_job(job_id)
                try:
                    _process_one(index, signal, profile, job_id)
                except Exception as exc:  # noqa: BLE001 — одна компания не должна ронять прогон
                    log.exception("сбой обработки компании %s", getattr(signal, "company", ""))
                    finish_job(job_id, "error", f"{type(exc).__name__}: {str(exc)[:180]}")
        else:
            from concurrent.futures import ThreadPoolExecutor, as_completed

            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {}
                for index, (signal, profile) in enumerate(picked, start=1):
                    if run_cancelled(run_id):
                        break
                    job_id = job_ids[index - 1]
                    start_job(job_id)
                    futures[pool.submit(_process_one, index, signal, profile, job_id)] = (index, signal)
                for fut in as_completed(futures):
                    index, signal = futures[fut]
                    try:
                        fut.result()
                    except Exception as exc:  # noqa: BLE001
                        log.exception("сбой обработки компании %s", getattr(signal, "company", ""))
                        finish_job(job_ids[index - 1], "error", f"{type(exc).__name__}: {str(exc)[:180]}")
            if run_cancelled(run_id):
                cancel_run_jobs(run_id)
                finish_run(run_id, "cancelled", "остановлен пользователем")
                return

        phones_total = counters["phones"]
        saved_total = counters["saved"]
        people_total = counters["people"]
        fresh_total = counters["fresh"]
        reused_total = counters["reused"]

        # Итог прогона должен говорить, откуда взялись контакты: иначе
        # «быстро» и «пусто» выглядят одинаково. Для реестра отдельная строка:
        # там важны найденные компании и честный ноль контактов, а не то,
        # сколько карточек пришло из базы.
        if source == "msp":
            summary = (
                f"{registry_label}: {saved_total} компаний, с человеком: {people_total}, "
                f"с телефоном: {phones_total}. Телефон берётся из карточки компании "
                "по ИНН, реестр его не публикует"
            )
            if registry_note:
                summary = f"{summary}. {registry_note}"
        else:
            summary = f"из базы: {reused_total}, собрано заново: {fresh_total}"
        _enrich_news(run_id, cfg)
        _enrich_activity(run_id, cfg)
        _enrich_whatsapp(run_id, cfg)
        _enrich_socials(run_id, cfg)
        finish_run(run_id, "done", summary)
    except HhError as exc:
        finish_run(run_id, "error", f"hh: {exc}")
    except Exception as exc:  # noqa: BLE001
        log.exception("прогон упал")
        finish_run(run_id, "error", f"{type(exc).__name__}: {exc}\n{traceback.format_exc()[:400]}")
    finally:
        # Браузер один на прогон; если не закрыть, останутся процессы Chromium.
        close_browser()


def start_in_background(**kwargs) -> int:
    """Создаёт прогон и запускает его в отдельном потоке.

    Второй одновременный прогон запрещён, и это не осторожность. Браузер один
    на процесс (`leadgen/browser.py` держит его в модульном состоянии), а
    `collect` закрывает его в `finally`. Два прогона внахлёст означают, что
    завершившийся первым гасит браузер под работающим вторым — тот получает
    `Target closed` на середине разбора. Плюс Playwright синхронного API
    привязан к потоку, который его создал.

    Поэтому: один прогон за раз. Второй запрос получает отказ с понятным
    текстом, а не тихо ломает первый.
    """
    if not _RUN_LOCK.acquire(blocking=False):
        raise RunBusy("прогон уже идёт: дождитесь завершения или откройте выдачу из базы")

    try:
        owner = kwargs.pop("owner", "")
        run_id = create_run(
            kwargs["query"],
            kwargs.get("area", "msk"),
            kwargs.get("pages", 3),
            kwargs.get("min_strength", "warm"),
            source=kwargs.get("source") or "",
            owner=owner,
        )
    except Exception:
        _RUN_LOCK.release()
        raise

    def _wrapped() -> None:
        try:
            collect(run_id=run_id, **kwargs)
        finally:
            _RUN_LOCK.release()

    thread = threading.Thread(target=_wrapped, daemon=True)
    thread.start()
    return run_id
