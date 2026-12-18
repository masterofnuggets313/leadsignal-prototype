"""Проверки готовности к параллельным воркерам: thread-local состояние браузера."""
from __future__ import annotations

import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from leadgen import browser  # noqa: E402

checks = 0


def ok(label: str) -> None:
    global checks
    checks += 1
    print(f"  ok  {label}")


def truthy(value, label: str) -> None:
    if not value:
        raise AssertionError(f"{label}: получено {value!r}")
    ok(label)


def main() -> int:
    main_state = browser._state()
    seen: list[int] = []

    def worker() -> None:
        seen.append(id(browser._state()))

    threads = [threading.Thread(target=worker) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    truthy(len(set(seen)) == 3, "у каждого потока своё состояние браузера")
    truthy(id(main_state) not in seen, "состояние главного потока отдельное")
    truthy(browser._state() is main_state, "в одном потоке состояние переиспользуется")

    print(f"\nвсе проверки пройдены ({checks})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
