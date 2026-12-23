"""Импорт исходной базы компаний: XLSX/CSV, сопоставление колонок, проверка, отчёт.

Зачем отдельный модуль. Выгрузка из Контура, DaData или самодельный список —
это разные колонки, разделители и кодировки. Импорт должен принять файл как
есть, дать человеку сопоставить колонки, проверить значения и вернуть отчёт:
сколько строк загружено, сколько дублей, сколько ошибок и почему.

Правило: исходные значения не перезаписываются нормализованными. В
нормализованном CSV остаются и оригинал, и приведённое значение.
"""
from __future__ import annotations

import csv
import io
import re
from pathlib import Path

# Поля системы: ключ → подпись для интерфейса.
FIELDS: dict[str, str] = {
    "name": "Название компании",
    "inn": "ИНН",
    "ogrn": "ОГРН",
    "site": "Сайт",
    "region": "Регион",
    "city": "Город",
    "address": "Адрес",
    "director": "Руководитель (ФИО)",
    "director_post": "Должность руководителя",
    "phones": "Телефоны",
    "emails": "Email",
    "segment": "Отрасль / ниша",
    "legal_name": "Юрлицо",
    "roles": "Целевые роли",
}

# Синонимы названий колонок: у Контура, DaData и самодельных списков разные.
SYNONYMS: dict[str, tuple[str, ...]] = {
    "name": ("name", "название", "компания", "наименование", "название компании",
             "наименование компании", "организация", "контрагент"),
    "inn": ("inn", "инн"),
    "ogrn": ("ogrn", "огрн"),
    "site": ("site", "сайт", "website", "url", "домен", "сайт компании"),
    "region": ("region", "регион", "область", "субъект", "субъект рф"),
    "city": ("city", "город", "населённый пункт", "населенный пункт"),
    "address": ("address", "адрес", "юридический адрес", "юр адрес", "юр. адрес", "фактический адрес"),
    "director": ("director", "director_name", "руководитель", "фио", "фио руководителя",
                 "генеральный директор", "директор"),
    "director_post": ("director_post", "post", "должность", "должность руководителя"),
    "phones": ("phone", "phones", "телефон", "телефоны", "тел", "тел.", "контактный телефон"),
    "emails": ("email", "emails", "e-mail", "mail", "почта", "почта компании", "электронная почта"),
    "segment": ("segment", "отрасль", "сфера", "ниша", "оквэд", "okved", "вид деятельности"),
    "legal_name": ("legal_name", "юрлицо", "юр. лицо", "юр лицо", "наименование юрлица"),
    "roles": ("roles", "роли", "должности", "целевые должности"),
}

# Порядок колонок нормализованного CSV (его читает load_list).
NORMALIZED_COLUMNS = (
    "name", "site", "inn", "ogrn", "city", "region", "segment", "roles",
    "phones", "emails", "director", "director_post", "address", "legal_name",
)


def _norm_header(value) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def auto_map(columns: list[str]) -> dict[str, str]:
    """Сопоставить колонки файла с полями системы по названиям."""
    mapping: dict[str, str] = {}
    lower = {col: _norm_header(col) for col in columns}
    used: set[str] = set()
    for field, synonyms in SYNONYMS.items():
        for col, norm in lower.items():
            if col in used:
                continue
            if norm in synonyms:
                mapping[field] = col
                used.add(col)
                break
    return mapping


def read_table(filename: str, data: bytes) -> tuple[list[str], list[dict]]:
    """Прочитать XLSX или CSV в (колонки, строки). Бросает ValueError с причиной."""
    suffix = Path(filename or "").suffix.lower()
    if suffix in (".xlsx", ".xlsm"):
        return _read_xlsx(data)
    if suffix == ".xls":
        raise ValueError("старый формат .xls не поддерживается — сохраните файл как .xlsx или .csv")
    return _read_csv(data)


def _read_csv(data: bytes) -> tuple[list[str], list[dict]]:
    text = None
    for enc in ("utf-8-sig", "cp1251", "utf-8"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("файл не читается как UTF-8 или Windows-1251")
    first = text.splitlines()[0] if text.splitlines() else ""
    delimiter = max((";", "\t", ","), key=first.count) if first.strip() else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    columns = [c for c in (reader.fieldnames or []) if c is not None and str(c).strip()]
    rows = []
    for row in reader:
        rows.append({str(k): ("" if v is None else str(v)).strip() for k, v in row.items() if k is not None})
    return columns, rows


def _read_xlsx(data: bytes) -> tuple[list[str], list[dict]]:
    try:
        from openpyxl import load_workbook  # noqa: PLC0415
    except ImportError as exc:  # noqa: BLE001
        raise ValueError("для XLSX нужен openpyxl — установите из requirements.txt") from exc
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    ws = wb.active
    it = ws.iter_rows(values_only=True)
    try:
        header = next(it)
    except StopIteration:
        raise ValueError("в файле нет строк") from None
    columns = [str(c).strip() if c is not None else "" for c in header]
    while columns and not columns[-1]:
        columns.pop()
    rows = []
    for values in it:
        row = {}
        for i, col in enumerate(columns):
            value = values[i] if i < len(values) else None
            row[col] = "" if value is None else str(value).strip()
        if any(row.values()):
            rows.append(row)
    wb.close()
    return columns, rows


# --------------------------------------------------------------- проверка


def _digits(value: str) -> str:
    return re.sub(r"\D", "", value or "")


def inn_valid(value: str) -> bool:
    """Проверка контрольной суммы ИНН (10 — юрлицо, 12 — ИП/физлицо)."""
    d = _digits(value)
    if len(d) == 10:
        coeffs = (2, 4, 10, 3, 5, 9, 4, 6, 8)
        check = sum(int(d[i]) * coeffs[i] for i in range(9)) % 11 % 10
        return check == int(d[9])
    if len(d) == 12:
        c1 = (7, 2, 4, 10, 3, 5, 9, 4, 6, 8)
        c2 = (3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8)
        n11 = sum(int(d[i]) * c1[i] for i in range(10)) % 11 % 10
        n12 = sum(int(d[i]) * c2[i] for i in range(11)) % 11 % 10
        return n11 == int(d[10]) and n12 == int(d[11])
    return False


def ogrn_valid(value: str) -> bool:
    d = _digits(value)
    if len(d) not in (13, 15):
        return False
    base = int(d[:-1])
    check = (base % 11) % 10 if len(d) == 13 else (base % 13) % 10
    return check == int(d[-1])


_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-zА-Яа-я]{2,}$")


def split_multi(value: str) -> list[str]:
    return [p.strip() for p in re.split(r"[;,\n]+", value or "") if p.strip()]


def normalize_row(mapped: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """Строка после сопоставления → нормализованная строка + список ошибок."""
    errors: list[str] = []
    row = {k: (mapped.get(k) or "").strip() for k in NORMALIZED_COLUMNS}

    name = row["name"]
    if not name:
        errors.append("не указано название компании")

    inn = _digits(row["inn"])
    if row["inn"] and not inn_valid(inn):
        errors.append(f"ИНН {row['inn']} не проходит контрольную сумму")
    row["inn"] = inn

    ogrn = _digits(row["ogrn"])
    if row["ogrn"] and not ogrn_valid(ogrn):
        errors.append(f"ОГРН {row['ogrn']} не проходит контрольную сумму")
    row["ogrn"] = ogrn

    site = row["site"].strip().lower()
    site = re.sub(r"^https?://", "", site).strip("/")
    if site and not re.match(r"^[a-z0-9.-]+\.[a-z]{2,}$", site):
        errors.append(f"сайт «{row['site']}» не похож на домен")
    row["site"] = site

    phones = split_multi(row["phones"])
    bad_phones = [p for p in phones if not (10 <= len(_digits(p)) <= 11)]
    for p in bad_phones:
        errors.append(f"телефон «{p}» не распознан")
    row["phones"] = ";".join(phones)

    emails = split_multi(row["emails"])
    bad_emails = [e for e in emails if not _EMAIL_RE.match(e)]
    for e in bad_emails:
        errors.append(f"email «{e}» не похож на адрес")
    row["emails"] = ";".join(emails)

    return row, errors


def dedupe_key(row: dict[str, str]) -> str:
    """Ключ дубля: ИНН, если он есть, иначе домен, иначе название."""
    if row.get("inn"):
        return "inn:" + row["inn"]
    if row.get("site"):
        return "site:" + row["site"]
    return "name:" + re.sub(r"[^a-zа-я0-9]+", "", (row.get("name") or "").lower())


def build_import(
    filename: str,
    data: bytes,
    mapping: dict[str, str],
    existing_keys: set[str] | None = None,
) -> dict:
    """Полный цикл: прочитать, сопоставить, проверить, отсеять дубли.

    Возвращает {rows, loaded, duplicates, errors, normalized_rows, report, columns}.
    `existing_keys` — ключи компаний, уже загруженных ранее (повторный импорт
    не создаёт дубли).
    """
    columns, raw_rows = read_table(filename, data)
    if not mapping.get("name"):
        raise ValueError("не выбрана колонка с названием компании")
    existing_keys = existing_keys or set()

    normalized: list[dict[str, str]] = []
    report: list[dict[str, str]] = []
    duplicates = 0
    seen: set[str] = set()

    for index, raw in enumerate(raw_rows, start=2):  # строка 1 — заголовок
        mapped = {field: raw.get(col, "") for field, col in mapping.items() if col in raw}
        row, errors = normalize_row(mapped)
        if errors:
            report.append({
                "row": str(index),
                "company": row.get("name") or "",
                "reason": "; ".join(errors),
            })
            if not row.get("name"):
                continue
        key = dedupe_key(row)
        if key in existing_keys or key in seen:
            duplicates += 1
            report.append({"row": str(index), "company": row.get("name") or "", "reason": "дубль"})
            continue
        seen.add(key)
        normalized.append(row)

    return {
        "columns": columns,
        "rows": len(raw_rows),
        "loaded": len(normalized),
        "duplicates": duplicates,
        "errors": sum(1 for item in report if item["reason"] != "дубль"),
        "normalized_rows": normalized,
        "report": report,
    }


def rows_to_csv(rows: list[dict[str, str]], columns: tuple[str, ...] = NORMALIZED_COLUMNS) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(columns), extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({c: row.get(c, "") for c in columns})
    return buffer.getvalue()


def report_to_csv(report: list[dict[str, str]]) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=["row", "company", "reason"])
    writer.writeheader()
    for item in report:
        writer.writerow(item)
    return buffer.getvalue()


from urllib.parse import urlsplit
_SITE_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_SITE_TLD = re.compile(r"[a-z]{2,63}|xn--[a-z0-9-]{1,59}")


def normalize_site_host(value: str) -> str:
    """Host only, no DNS or requests; paths, tokens and fragment are not targets."""
    raw = (value or "").strip()
    if not raw or len(raw) > 2048 or any(ord(ch) < 33 or ord(ch) == 127 for ch in raw) or "\\" in raw:
        return ""
    try:
        url = urlsplit(raw if "://" in raw else "https://" + raw)
        if url.scheme not in {"http", "https"} or not url.netloc or "@" in url.netloc:
            return ""
        if url.port is not None and url.port != (443 if url.scheme == "https" else 80):
            return ""
        hostname = (url.hostname or "").rstrip(".")
        host = hostname.encode("idna").decode("ascii").lower()
    except (ValueError, UnicodeError):
        return ""
    labels = host.split(".")
    if len(host) > 253 or len(labels) < 2 or not _SITE_TLD.fullmatch(labels[-1]):
        return ""
    if labels[-1] in {"local", "localhost", "internal", "lan", "home", "corp"}:
        return ""
    return host if all(_SITE_LABEL.fullmatch(label) for label in labels) else ""
