"""Проверки импорта исходной базы: колонки, XLSX/CSV, проверки, дубли, отчёт."""
from __future__ import annotations

import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from leadgen import importer  # noqa: E402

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
    # 1. Авто-сопоставление колонок: русские и английские варианты.
    m = importer.auto_map(["Название", "ИНН", "Телефон", "E-mail", "Сайт", "Город"])
    eq(m.get("name"), "Название", "колонка названия сопоставлена")
    eq(m.get("inn"), "ИНН", "колонка ИНН сопоставлена")
    eq(m.get("phones"), "Телефон", "колонка телефона сопоставлена")
    eq(m.get("emails"), "E-mail", "колонка почты сопоставлена")
    eq(m.get("site"), "Сайт", "колонка сайта сопоставлена")
    eq(m.get("city"), "Город", "колонка города сопоставлена")

    # 2. CSV с разделителем «;» и cp1251.
    csv_text = "Название;ИНН;Телефон;E-mail\nООО Ромашка;7707083893;+7 495 123-45-67;info@romashka.ru\n"
    cols, rows = importer.read_table("base.csv", csv_text.encode("cp1251"))
    eq(len(cols), 4, "колонки CSV прочитаны")
    eq(len(rows), 1, "строки CSV прочитаны")
    eq(rows[0]["Название"], "ООО Ромашка", "кириллица из cp1251 не побилась")

    # 3. XLSX читается (если установлен openpyxl).
    try:
        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        ws.append(["name", "inn", "phone"])
        ws.append(["ООО Лютик", "7707083893", "+74951234567"])
        buf = io.BytesIO()
        wb.save(buf)
        cols_x, rows_x = importer.read_table("base.xlsx", buf.getvalue())
        eq(cols_x, ["name", "inn", "phone"], "колонки XLSX прочитаны")
        eq(rows_x[0]["name"], "ООО Лютик", "строка XLSX прочитана")
    except ImportError:
        print("  --  openpyxl не установлен, XLSX пропущен")

    # 4. Проверка значений.
    row, errors = importer.normalize_row({
        "name": "ООО Ромашка", "inn": "7707083893", "ogrn": "1027700132195",
        "site": "https://www.romashka.ru/", "phones": "+7 (495) 123-45-67; 74959876543",
        "emails": "info@romashka.ru",
    })
    eq(errors, [], "корректная строка без ошибок")
    eq(row["site"], "www.romashka.ru", "сайт нормализован в домен")
    eq(len(importer.split_multi(row["phones"])), 2, "несколько телефонов сохранены")

    _, errors = importer.normalize_row({"name": "ООО Ромашка", "inn": "7707083890"})
    truthy(any("ИНН" in e for e in errors), "битый ИНН поймали")
    _, errors = importer.normalize_row({"name": "ООО Ромашка", "phones": "12345", "emails": "не-почта"})
    truthy(any("телефон" in e for e in errors), "битый телефон поймали")
    truthy(any("email" in e for e in errors), "битая почта поймана")
    _, errors = importer.normalize_row({"name": ""})
    truthy(any("название" in e for e in errors), "пустое название поймали")

    # 5. Импорт: дубли внутри файла, ошибки, отчёт.
    data = (
        "name;inn;phone;email\n"
        "ООО Ромашка;7707083893;+74951234567;info@romashka.ru\n"
        "ООО Ромашка-дубль;7707083893;+74951234567;info@romashka.ru\n"
        ";7707083893;;\n"
        "ООО Лютик;7724220081;+74959876543;l@lutik.ru\n"
    ).encode("utf-8")
    mapping = {"name": "name", "inn": "inn", "phones": "phone", "emails": "email"}
    result = importer.build_import("base.csv", data, mapping)
    eq(result["rows"], 4, "строк в файле — 4")
    eq(result["loaded"], 2, "загружено уникальных — 2")
    eq(result["duplicates"], 1, "дубль по ИНН отсеян")
    eq(result["errors"], 1, "строка без названия — ошибка")
    truthy(any(r["reason"] == "дубль" for r in result["report"]), "дубль попал в отчёт")
    truthy(any("название" in r["reason"] for r in result["report"]), "ошибка попала в отчёт")

    # 6. Повторный импорт: дубли против уже известных компаний.
    result2 = importer.build_import("base.csv", data, mapping, existing_keys={"inn:7707083893", "inn:7724220081"})
    eq(result2["loaded"], 0, "повторный импорт ничего не загрузил")
    eq(result2["duplicates"], 3, "все валидные строки — дубли")

    # 7. Без колонки названия импорт не идёт.
    try:
        importer.build_import("base.csv", data, {"inn": "inn"})
        raise AssertionError("ожидали ошибку про отсутствие name")
    except ValueError:
        ok("без колонки названия — понятная ошибка")

    print(f"\nвсе проверки пройдены ({checks})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
