"""Один прогон всех проверок с итогом.

Каждый файл в tests это отдельный скрипт: печатает «ok» по строке на
проверку и возвращает 0 или 1. Число проверок заранее не известно, потому
что часть идет в циклах по таблицам случаев, поэтому итог считается по
напечатанным строкам, а не по `checks.append` в исходниках.

    python tests/run_all.py
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"


def main() -> int:
    files = sorted(TESTS.glob("test_*.py"))
    if not files:
        print("файлов с проверками не найдено")
        return 1

    total = 0
    failed: list[tuple[str, str]] = []
    for path in files:
        proc = subprocess.run(
            [sys.executable, str(path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        total += sum(1 for line in out.splitlines() if line.startswith("  ok"))
        if proc.returncode != 0:
            fails = [line.strip() for line in out.splitlines() if "ФЕЙЛ" in line]
            failed.append((path.name, "; ".join(fails[:3]) or out.strip()[-200:]))

    for name, reason in failed:
        print(f"СБОЙ {name}: {reason}")

    print()
    print(f"файлов: {len(files)}, проверок: {total}, файлов со сбоем: {len(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
