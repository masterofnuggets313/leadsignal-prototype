#!/usr/bin/env python3
"""Прогон по расписанию: то, что запускает cron.

Зачем отдельный скрипт, а не кнопка в интерфейсе. Расписание — это когда
человека нет за компьютером. Прогон должен идти сам, а результат оседать
в журнале наблюдений: тогда к утру в карточках видно, что появилось нового
за ночь.

Параметры берутся из раздела `schedule` в config.yaml, чтобы менять их без
правки crontab. Один одновременный прогон: если идёт ручной, расписание
честно пропускает запуск и пишет об этом в лог, а не ломает чужую работу.

    python scheduled_run.py
    python scheduled_run.py --query "клининг" --limit 20
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "webapp"))

import store  # noqa: E402
import runner  # noqa: E402
from leadgen.pipeline import load_config  # noqa: E402

log = logging.getLogger("scheduled_run")


def main() -> int:
    parser = argparse.ArgumentParser(description="Прогон по расписанию")
    parser.add_argument("--query", default="", help="переопределить нишу из конфига")
    parser.add_argument("--limit", type=int, default=0, help="переопределить лимит")
    parser.add_argument("--timeout", type=int, default=3600, help="сколько ждать, секунды")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")

    cfg = load_config()
    sched = cfg.get("schedule") or {}
    if not sched.get("enabled", False):
        log.info("расписание выключено в config.yaml (schedule.enabled) — выхожу")
        return 0

    params = {
        "query": args.query or sched.get("query") or "менеджер по продажам",
        "area": sched.get("area") or "msk",
        "pages": int(sched.get("pages") or 2),
        "min_strength": sched.get("min_strength") or "warm",
        "limit": args.limit or int(sched.get("limit") or 30),
        "mode": sched.get("mode") or "auto",
        "source": sched.get("source") or "hh",
        "region": sched.get("region") or "",
        "city": sched.get("city") or "",
    }

    store.init_db()
    try:
        run_id = runner.start_in_background(**params)
    except runner.RunBusy:
        log.info("прогон уже идёт — расписание пропускает запуск")
        return 0

    log.info("прогон %s запущен: %s", run_id, params["query"])
    deadline = time.time() + args.timeout
    while time.time() < deadline:
        time.sleep(10)
        run = store.get_run(run_id)
        if run and run.get("status") in ("done", "error"):
            log.info(
                "прогон %s завершён: %s, компаний %s, людей %s",
                run_id, run.get("status"),
                run.get("companies_total"), run.get("people_total"),
            )
            return 0 if run.get("status") == "done" else 1
    log.warning("прогон %s не завершился за %s с", run_id, args.timeout)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
