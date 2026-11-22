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
from leadgen.companies import load_list  # noqa: E402
from leadgen.verdicts import apply_to_resolution  # noqa: E402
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
        # Откуда берутся компании. Явный выбор из интерфейса сильнее конфига:
        # иначе закупки и вакансии не различить, и человек получает в выдаче
        # не то, что просил.
        source = source or (cfg.get("sources") or {}).get("signals") or "hh"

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

        if source == "list":
            csv_path = (cfg.get("sources") or {}).get("company_list") or "data/companies.csv"
            pairs = load_list(csv_path)
            if not pairs:
                finish_run(run_id, "error", f"список компаний пуст или не найден: {csv_path}")
                return
            progress(run_id, f"Список компаний: {len(pairs)}. Резолв…")
            picked = pairs[:limit]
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
                    niches = sorted({n.niche for n in notices if n.niche})
                    finish_run(
                        run_id,
                        "error",
                        f"в собранных закупках нет ниши «{query}». Есть: {', '.join(niches)}",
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
                    f"Регионы в файле: {', '.join(regions[:8])}",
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

        for index, (signal, profile) in enumerate(picked, start=1):
            progress(
                run_id,
                f"[{index}/{len(picked)}] {signal.company}: профиль и резолв…",
            )
            if profile is None:
                profile = employer_profile(signal.employer_id)

            if not profile or not profile.domain:
                add_company(run_id, signal, profile)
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

            # Ручные решения человека сильнее автоматики: «не тот» убираем,
            # «тот» поднимаем до подтверждённого. Без этого тёзки всплывали
            # бы в каждом прогоне, и разметку пришлось бы делать заново.
            apply_to_resolution(resolution, get_verdicts(), cfg)

            # company.inn заполняется обходом сайта, поэтому читаем его
            # после process, а не до.
            party = pipeline.egrul.last_party
            company_id = add_company(
                run_id,
                signal,
                profile,
                party=party,
                egrul_note=pipeline.egrul.last_note,
                company_channels=resolution.company_channels,
            )

            people = [p for p in (resolution.person,) if p is not None]
            for person in people:
                add_person(company_id, person, resolution)

        finish_run(
            run_id,
            "done",
            # Итог прогона должен говорить, откуда взялись контакты: иначе
            # «быстро» и «пусто» выглядят одинаково.
            f"из базы: {reused_total}, собрано заново: {fresh_total}",
        )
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
