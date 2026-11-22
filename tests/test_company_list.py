"""Отбор из списка компаний по запросу.

Источник «Список компаний» читает готовый CSV. Пока запрос к нему не
применялся, «логистика» отдавала первые строки файла, где лежат дизайн-студии:
в подписи прогона одно, в таблице другое, и это читается как поломка поиска.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from leadgen.companies import filter_by_query, load_list  # noqa: E402

CSV = """name,site,inn,city,segment,roles
ТрансЛогистик,translog.ru,,Казань,грузоперевозки,
Логистические решения,logres.ru,,Москва,складская логистика,
Студия Артемия Лебедева,tema.ru,,Москва,digital-агентство,
Клининг-Сервис,clean.ru,,Екатеринбург,уборка помещений,
,,,,
"""


def main() -> int:
    checks: list[tuple[str, bool]] = []

    folder = Path(tempfile.mkdtemp())
    path = folder / "companies.csv"
    path.write_text(CSV, encoding="utf-8")

    pairs = load_list(path)
    checks.append(("файл прочитан, пустая строка пропущена", len(pairs) == 4))

    def names(query: str) -> list[str]:
        return [signal.company for signal, _ in filter_by_query(pairs, query)]

    checks.append(("пустой запрос отдает весь файл", len(names("")) == 4))
    checks.append(("пробелы вместо запроса тоже весь файл", len(names("   ")) == 4))

    logistics = names("логистика")
    checks.append(("по нише нашлись обе логистические компании",
                   set(logistics) == {"ТрансЛогистик", "Логистические решения"}))
    checks.append(("дизайн-студия в логистику не попала",
                   "Студия Артемия Лебедева" not in logistics))

    checks.append(("основа слова ловит другую форму",
                   "ТрансЛогистик" in names("логистические")))
    checks.append(("по отрасли из файла тоже работает",
                   names("digital") == ["Студия Артемия Лебедева"]))
    checks.append(("по городу работает", "Клининг-Сервис" in names("екатеринбург")))
    checks.append(("чего нет, того нет: пустой результат",
                   names("логистика") != [] and names("фармацевтика") == []))
    checks.append(("регистр запроса не важен", names("ЛОГИСТИКА") == logistics))
    checks.append(("слишком короткий запрос не фильтрует, отдает весь файл",
                   len(names("я")) == 4))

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
