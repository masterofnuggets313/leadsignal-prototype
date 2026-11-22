"""Имя файла в выгрузке: кириллица не должна ломать заголовок.

Заголовки HTTP кодируются в latin-1. Пока имя файла собиралось из запроса
напрямую, выгрузка по нише «клининг» отдавала 500 вместо файла: русские буквы
в Content-Disposition не кодируются. Проверка держит это закрытым.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT))

from app import _attachment_name  # noqa: E402


def main() -> int:
    checks: list[tuple[str, bool]] = []

    for query in ["клининг", "строительные материалы", "", "  ", "IT", "ооо «рога»"]:
        header = _attachment_name(query)
        # Главное: заголовок должен кодироваться в latin-1, иначе Starlette
        # падает уже на отправке ответа.
        try:
            header.encode("latin-1")
            latin_ok = True
        except UnicodeEncodeError:
            latin_ok = False
        checks.append((f"«{query}» кодируется в latin-1", latin_ok))
        checks.append((f"«{query}» имя файла оканчивается на .csv",
                       header.split("filename=")[1].split(";")[0].endswith('.csv"')))
        checks.append((f"«{query}» есть имя по RFC 5987", "filename*=UTF-8''" in header))

    header = _attachment_name("клининг")
    checks.append(("кириллица попала в filename* в процентной записи",
                   "%D0%BA%D0%BB%D0%B8%D0%BD%D0%B8%D0%BD%D0%B3" in header))
    checks.append(("ascii-запасное имя не пустое", 'filename="base-export.csv"' in header))

    header = _attachment_name("строительные материалы")
    checks.append(("пробел стал дефисом в запасном имени",
                   'filename="base-export.csv"' in header))
    checks.append(("пробел стал дефисом в основном имени",
                   "base-%D1%81%D1%82%D1%80%D0%BE%D0%B8%D1%82" in header))

    header = _attachment_name("it")
    checks.append(("латиница остается как есть", 'filename="base-it.csv"' in header))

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
    sys.exit(main())
