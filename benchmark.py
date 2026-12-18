"""Нагрузочный тест очереди обработки компаний.

Два режима:

1. `python benchmark.py queue --companies 200 --workers 2` — синтетический
   тест самой очереди: задания, попытки, ошибки, параллельность. Внешние
   источники НЕ вызываются: время работы этапа имитируется задержкой.
2. `python benchmark.py report` — сведения по реальным прогонам из БД
   (общее время, время на компанию, задания, ошибки, контакты, источники).

Не выдавать синтетический результат за производительность реального
пайплайна: реальные внешние API (Firecrawl, hh, Telegram) имеют свои лимиты.
"""
from __future__ import annotations

import argparse
import json
import random
import sqlite3
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "webapp"))

import store  # noqa: E402


def bench_queue(companies: int, workers: int, fail_rate: float,
                work_ms: int) -> dict:
    """Синтетический прогон: N заданий, M воркеров, сбой и повтор."""
    random.seed(42)
    store.DB_PATH = Path(tempfile.mkdtemp()) / "bench.sqlite3"
    store.init_db()
    with store.connect() as conn:
        cur = conn.execute(
            "INSERT INTO runs (query, area, pages, min_strength, status, created_at)"
            " VALUES ('benchmark', 'msk', 1, 'warm', 'running', datetime('now'))"
        )
        run_id = int(cur.lastrowid)

    job_ids = [
        store.create_job(run_id, f"Компания {i}", company_key=f"name:company{i}")
        for i in range(companies)
    ]

    def work(job_id: int) -> None:
        store.start_job(job_id)
        time.sleep((work_ms / 1000.0) * (0.8 + 0.4 * random.random()))
        if random.random() < fail_rate:
            store.finish_job(job_id, "error", "синтетический сбой")
            # одна повторная попытка
            store.start_job(job_id)
            time.sleep((work_ms / 1000.0) * 0.5)
            store.finish_job(job_id, "done")
        else:
            store.finish_job(job_id, "done")

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(work, job_ids))
    elapsed = time.perf_counter() - started

    stats = store.job_stats(run_id)
    retries = sum(1 for j in store.list_jobs(run_id, limit=companies) if j["attempts"] > 1)
    return {
        "mode": "synthetic-queue",
        "companies": companies,
        "workers": workers,
        "fail_rate": fail_rate,
        "work_ms": work_ms,
        "total_seconds": round(elapsed, 2),
        "seconds_per_company": round(elapsed / companies, 4),
        "jobs": stats,
        "jobs_with_retry": retries,
        "completed": stats.get("done", 0),
    }


def report_real(db_path: Path, limit: int = 20) -> dict:
    """Сведения по реальным прогонам (без внешних вызовов)."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT id, status, companies_total, people_total, created_at, finished_at, note"
        " FROM runs ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
    sources = conn.execute(
        "SELECT name, calls, ok_calls, errors, total_ms FROM sources ORDER BY calls DESC LIMIT 6"
    ).fetchall()
    out = []
    for row in rows:
        if not row["finished_at"] or not row["created_at"]:
            duration = None
        else:
            try:
                from datetime import datetime

                a = datetime.fromisoformat(row["created_at"])
                b = datetime.fromisoformat(row["finished_at"])
                duration = round((b - a).total_seconds(), 1)
            except ValueError:
                duration = None
        jobs = conn.execute(
            "SELECT stage, COUNT(*) n, SUM(attempts) attempts FROM jobs WHERE run_id = ? GROUP BY stage",
            (row["id"],),
        ).fetchall()
        out.append({
            "run": row["id"],
            "status": row["status"],
            "companies": row["companies_total"],
            "people": row["people_total"],
            "duration_seconds": duration,
            "jobs": {j["stage"]: {"count": j["n"], "attempts": j["attempts"]} for j in jobs},
            "note": (row["note"] or "")[:100],
        })
    return {
        "mode": "real-runs",
        "runs": out,
        "sources": [
            {"name": s["name"], "calls": s["calls"], "ok": s["ok_calls"],
             "errors": s["errors"], "ms": s["total_ms"]}
            for s in sources
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    q = sub.add_parser("queue")
    q.add_argument("--companies", type=int, default=200)
    q.add_argument("--workers", type=int, default=2)
    q.add_argument("--fail-rate", type=float, default=0.05)
    q.add_argument("--work-ms", type=int, default=60)
    sub.add_parser("report").add_argument("--db", default=str(ROOT / "webapp" / "data.sqlite3"))

    args = parser.parse_args()
    if args.command == "queue":
        result = bench_queue(args.companies, args.workers, args.fail_rate, args.work_ms)
    else:
        result = report_real(Path(args.db))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
