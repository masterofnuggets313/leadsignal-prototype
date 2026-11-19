"""Проверка, что второй прогон не запускается поверх первого.

Браузер в проекте один на процесс: `leadgen/browser.py` держит его в модульном
состоянии, а `collect` закрывает в `finally`. Два прогона внахлёст — это когда
завершившийся первым гасит браузер под работающим вторым, и тот падает с
`Target closed` на середине разбора. Плюс синхронный API Playwright привязан
к потоку, который его создал, так что переиспользовать браузер из другого
потока нельзя в принципе.

Проверяется только отказ: полноценный прогон требует сети и ключей, а здесь
важно, что второй запуск не начинается молча.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "webapp"))

import runner  # noqa: E402


def main() -> int:
    checks: list[tuple[str, bool]] = []

    # Занимаем замок так, как это делает идущий прогон.
    runner._RUN_LOCK.acquire()
    try:
        raised = None
        try:
            runner.start_in_background(query="тест", area="msk", pages=1,
                                       min_strength="warm", limit=1)
        except runner.RunBusy as exc:
            raised = exc
        checks.append(("второй прогон отклонён", raised is not None))
        checks.append(("причина названа по-русски",
                       raised is not None and "уже идёт" in str(raised)))
    finally:
        runner._RUN_LOCK.release()

    checks.append(("после отказа замок свободен", not runner._RUN_LOCK.locked()))

    failed = [name for name, ok in checks if not ok]
    for name, ok in checks:
        print(f"  {'ok' if ok else 'ФЕЙЛ'}  {name}")

    print()
    if failed:
        print(f"провалено {len(failed)} из {len(checks)}")
        return 1
    print(f"все проверки пройдены ({len(checks)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
