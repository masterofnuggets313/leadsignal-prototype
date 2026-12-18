"""Проверки очереди заданий: старт, завершение, восстановление, отмена, статистика."""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "webapp"))

import store  # noqa: E402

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
        raise AssertionError(f"{label}: получено {value!r}")
    ok(label)


def main() -> int:
    store.DB_PATH = Path(tempfile.mkdtemp()) / "jobs.sqlite3"
    store.init_db()

    with store.connect() as conn:
        cur = conn.execute(
            "INSERT INTO runs (query, area, pages, min_strength, status, created_at)"
            " VALUES ('', 'msk', 1, 'warm', 'running', datetime('now'))"
        )
        run_id = int(cur.lastrowid)

    j1 = store.create_job(run_id, "ООО Альфа")
    j2 = store.create_job(run_id, "ООО Бета")
    j3 = store.create_job(run_id, "ООО Гамма")
    eq(len(store.list_jobs(run_id)), 3, "созданы три задания")

    # 1. Старт и завершение.
    store.start_job(j1)
    jobs = {j["id"]: j for j in store.list_jobs(run_id)}
    eq(jobs[j1]["stage"], "running", "задание взято в работу")
    eq(jobs[j1]["attempts"], 1, "попытка учтена")
    store.finish_job(j1, "done")
    eq({j["id"]: j for j in store.list_jobs(run_id)}[j1]["stage"], "done", "задание завершено")

    # 2. Восстановление после «падения» процесса.
    store.start_job(j2)  # висит в running, как будто процесс упал
    recovered = store.recover_jobs()
    eq(recovered, 1, "одно зависшее задание восстановлено")
    jobs = {j["id"]: j for j in store.list_jobs(run_id)}
    eq(jobs[j2]["stage"], "pending", "зависшее задание возвращено в очередь")
    eq(jobs[j1]["stage"], "done", "завершённое не тронуто")

    # 3. Бесконечных повторов нет: исчерпал попытки — ошибка.
    with store.connect() as conn:
        conn.execute("UPDATE jobs SET attempts = max_attempts WHERE id = ?", (j2,))
        conn.execute("UPDATE jobs SET stage = 'running' WHERE id = ?", (j2,))
    store.recover_jobs()
    eq({j["id"]: j for j in store.list_jobs(run_id)}[j2]["stage"], "error",
       "после исчерпания попыток — ошибка, а не вечный повтор")

    # 4. Отмена прогона.
    with store.connect() as conn:
        conn.execute("UPDATE runs SET status = 'cancelled' WHERE id = ?", (run_id,))
    truthy(store.run_cancelled(run_id), "флаг отмены виден раннеру")
    store.cancel_run_jobs(run_id)
    eq({j["id"]: j for j in store.list_jobs(run_id)}[j3]["stage"], "cancelled",
       "ожидающее задание отменено")

    # 5. Статистика по стадиям.
    stats = store.job_stats(run_id)
    eq(stats.get("done"), 1, "в статистике одно завершённое")
    eq(stats.get("error"), 1, "в статистике одна ошибка")
    eq(stats.get("cancelled"), 1, "в статистике одна отмена")

    # 6. Ошибка с текстом сохраняется.
    j4 = store.create_job(run_id, "ООО Дельта")
    store.start_job(j4)
    store.finish_job(j4, "error", "TimeoutError: сайт не ответил")
    job4 = {j["id"]: j for j in store.list_jobs(run_id)}[j4]
    eq(job4["error"], "TimeoutError: сайт не ответил", "текст ошибки сохранён")

    print(f"\nвсе проверки пройдены ({checks})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
