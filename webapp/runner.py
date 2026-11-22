"""Живой прогон: hh → профиль работодателя → пайплайн резолва → SQLite.

Запускается в фоновом потоке, чтобы браузер не ждал две минуты в одном запросе.
Прогресс пишется в runs.note — фронтенд его опрашивает.
"""
from __future__ import annotations

import logging
import sys
import threading
import traceback
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(HERE))

from leadgen.hh import (  # noqa: E402
    AREA_MOSCOW,
    AREA_RUSSIA,
    HhError,
    employer_profile,
    enrich_with_totals,
    hiring_signals,
)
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
    add_person,
    apply_verdicts_to_company,
    clone_company,
    connect,
    count_base_companies,
    create_run,
    find_reusable,
    finish_run,
    get_verdicts,
    list_base_companies,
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
            csv_path = (cfg.get("sources") or {}).get("company_list") or "data/companies.csv"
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
            for index, signal in enumerate(signals, start=1):
                notice = signal.notice
                resolution = tenders.build_resolution(notice, cfg)
                apply_to_resolution(resolution, manual, cfg)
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

        for index, (signal, profile) in enumerate(picked, start=1):
            progress(
                run_id,
                f"[{index}/{len(picked)}] {signal.company}: профиль и резолв…",
            )
            if profile is None and getattr(signal, "employer_id", ""):
                # Только если профиль вообще может быть: у компании из реестра
                # ФНС нет employer_id, и запрос уходил на пустой адрес hh,
                # тратя по несколько секунд на каждую из сотни компаний.
                profile = employer_profile(signal.employer_id)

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
                    people = pipeline.egrul.lookup(company)
                # Сайта нет, значит телефона с сайта тоже нет. У компании из
                # реестра это единственный шанс получить номер: без него в
                # карточке нечего показывать, кроме названия.
                contact_channels = pipeline.companium_channels(company, [])
                if any(channel.kind == "phone" for channel in contact_channels):
                    phones_total += 1
                company_id = add_company(
                    run_id,
                    signal,
                    profile,
                    party=pipeline.egrul.last_party,
                    egrul_note=pipeline.egrul.last_note or pipeline.companium_note,
                    company_channels=contact_channels,
                )
                saved_total += 1
                if people:
                    resolution = build_resolution(company, people, cfg)
                    apply_to_resolution(resolution, get_verdicts(), cfg)
                    for person in [p for p in (resolution.person,) if p is not None]:
                        add_person(company_id, person, resolution)
                    people_total += 1
                continue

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
                    reused_total += 1
                    saved_total += 1
                    progress(
                        run_id,
                        f"[{index}/{len(picked)}] {signal.company}: из базы, "
                        f"проверено {known['age_text']}",
                    )
                    continue

            try:
                resolution = pipeline.process(company)
            except Exception as exc:  # noqa: BLE001 — одна компания не должна ронять прогон
                log.exception("сбой пайплайна на %s", company.name)
                # Сбой должен быть виден в карточке, а не выглядеть как
                # «контактов нет»: иначе пустая строка врёт о причине.
                add_company(
                    run_id,
                    signal,
                    profile,
                    egrul_note=f"сбой пайплайна: {type(exc).__name__}: {str(exc)[:180]}",
                )
                continue

            fresh_total += 1
            saved_total += 1

            # Ручные решения человека сильнее автоматики: «не тот» убираем,
            # «тот» поднимаем до подтверждённого. Без этого тёзки всплывали
            # бы в каждом прогоне, и разметку пришлось бы делать заново.
            apply_to_resolution(resolution, get_verdicts(), cfg)

            # company.inn заполняется обходом сайта, поэтому читаем его
            # после process, а не до.
            party = pipeline.egrul.last_party
            # Причина «нет телефона» должна быть видна в карточке: иначе
            # пустой контакт читается как небрежность сбора.
            note = " ".join(
                part for part in (pipeline.egrul.last_note, pipeline.companium_note) if part
            )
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
            people_total += len(people)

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
        run_id = create_run(
            kwargs["query"],
            kwargs.get("area", "msk"),
            kwargs.get("pages", 3),
            kwargs.get("min_strength", "warm"),
            source=kwargs.get("source") or "",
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
