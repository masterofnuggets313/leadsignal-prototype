"""Выгрузка демо-базы контактов из прогона по закупкам.

Собирает плоскую таблицу для показа: заказчик, ниша, ФИО, должность,
почта, телефон, цена извещения, ссылка. Пишет CSV и читаемую HTML-страницу.

    python demo_export.py --run run18.json --tenders data/tenders.json \
        --out-csv "../work finder/Демо-база-закупки.csv" \
        --out-html "../work finder/Демо-база-закупки.html"
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

REG_RE = re.compile(r"regNumber=(\d+)")

FIELDS = [
    "niche",
    "customer",
    "person",
    "role",
    "email",
    "phone",
    "law",
    "price",
    "deadline",
    "subject",
    "score",
    "verdict",
    "url",
]


def load_notices(path: Path) -> dict[str, dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    notices = data.get("notices") if isinstance(data, dict) else data
    return {str(n.get("reg_number")): n for n in notices or []}


def pretty_phone(raw: str) -> str:
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 11 and digits[0] in "78":
        return f"+7 {digits[1:4]} {digits[4:7]}-{digits[7:9]}-{digits[9:11]}"
    if len(digits) == 10:
        return f"+7 {digits[0:3]} {digits[3:6]}-{digits[6:8]}-{digits[8:10]}"
    return raw or ""


def money(value) -> str:
    if not value:
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    if number >= 1_000_000:
        return f"{number / 1_000_000:.1f} млн руб."
    if number >= 1_000:
        return f"{number / 1_000:.0f} тыс. руб."
    return f"{number:.0f} руб."


def build_rows(leads: list[dict], notices: dict[str, dict]) -> list[dict]:
    rows: list[dict] = []
    for lead in leads:
        url = lead.get("vacancy_url") or ""
        found = REG_RE.search(url)
        notice = notices.get(found.group(1)) if found else None
        notice = notice or {}
        rows.append(
            {
                "niche": notice.get("niche") or "",
                "customer": notice.get("customer") or lead.get("name") or "",
                "person": lead.get("person") or notice.get("contact_person") or "",
                "role": lead.get("role") or "",
                "email": notice.get("email") or (lead.get("best_value") if lead.get("best_kind") == "email" else "") or "",
                "phone": pretty_phone(notice.get("phone") or ""),
                "law": notice.get("law") or "",
                "price": money(notice.get("price")),
                "deadline": notice.get("deadline") or "",
                "subject": (notice.get("subject") or "").strip(),
                "score": lead.get("score"),
                "verdict": lead.get("verdict") or "",
                "url": url,
            }
        )
    rows.sort(key=lambda r: (r["niche"], r["customer"]))
    return rows


def write_csv(rows: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS, delimiter=";")
        writer.writeheader()
        writer.writerows(rows)


def stats(rows: list[dict]) -> dict:
    by_niche = Counter(r["niche"] or "без ниши" for r in rows)
    return {
        "companies": len(rows),
        "with_person": sum(1 for r in rows if r["person"]),
        "with_email": sum(1 for r in rows if r["email"]),
        "with_phone": sum(1 for r in rows if r["phone"]),
        "with_both": sum(1 for r in rows if r["email"] and r["phone"]),
        "law44": sum(1 for r in rows if r["law"] == "44"),
        "law223": sum(1 for r in rows if r["law"] == "223"),
        "by_niche": by_niche.most_common(),
    }


def cut(text: str, size: int) -> str:
    """Обрезать предмет закупки по границе слова, чтобы строка не рвалась."""
    text = (text or "").strip()
    if len(text) <= size:
        return text
    head = text[:size]
    space = head.rfind(" ")
    if space > size * 0.6:
        head = head[:space]
    return head.rstrip(" ,.;:") + " …"


def esc(value) -> str:
    return html.escape("" if value is None else str(value))


def write_html(rows: list[dict], path: Path, source_note: str) -> None:
    s = stats(rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    niches = "".join(
        f'<span class="niche">{esc(name)} <b>{count}</b></span>' for name, count in s["by_niche"]
    )
    cards = [
        ("заказчиков", s["companies"]),
        ("с ФИО", s["with_person"]),
        ("с почтой", s["with_email"]),
        ("с телефоном", s["with_phone"]),
        ("почта и телефон", s["with_both"]),
    ]
    cards_html = "".join(
        f'<div class="card"><span class="num">{value}</span><span class="cap">{esc(label)}</span></div>'
        for label, value in cards
    )
    body = []
    for row in rows:
        body.append(
            "<tr>"
            f'<td class="niche-cell">{esc(row["niche"])}</td>'
            f'<td><div class="org">{esc(row["customer"])}</div>'
            f'<div class="subj">{esc(cut(row["subject"], 110))}</div></td>'
            f'<td>{esc(row["person"])}<div class="role">{esc(row["role"])}</div></td>'
            f'<td><a href="mailto:{esc(row["email"])}">{esc(row["email"])}</a></td>'
            f'<td class="phone">{esc(row["phone"])}</td>'
            f'<td class="num-cell">{esc(row["price"])}</td>'
            f'<td>{esc(row["deadline"])}</td>'
            f'<td><a class="src" href="{esc(row["url"])}" target="_blank" rel="noreferrer">извещение</a></td>'
            "</tr>"
        )
    html_text = f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<title>Демо-база контактов из закупок</title>
<style>
  :root {{
    --bg: #0f1115; --panel: #171a21; --line: #262b35; --text: #e7eaf0;
    --muted: #98a2b3; --accent: #2dd4bf; --warm: #f59e0b;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; padding: 32px 28px 60px; background: var(--bg); color: var(--text);
    font: 14px/1.5 "Segoe UI", Roboto, Arial, sans-serif; }}
  h1 {{ margin: 0 0 6px; font-size: 24px; font-weight: 650; letter-spacing: -0.2px; }}
  .lead {{ margin: 0 0 22px; color: var(--muted); max-width: 900px; }}
  .cards {{ display: flex; gap: 12px; flex-wrap: wrap; margin-bottom: 18px; }}
  .card {{ background: var(--panel); border: 1px solid var(--line); border-radius: 12px;
    padding: 12px 16px; min-width: 118px; }}
  .card .num {{ display: block; font-size: 24px; font-weight: 700; color: var(--accent); }}
  .card .cap {{ color: var(--muted); font-size: 12px; }}
  .niches {{ display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 22px; }}
  .niche {{ background: rgba(45,212,191,.1); border: 1px solid rgba(45,212,191,.28);
    color: var(--accent); border-radius: 999px; padding: 3px 11px; font-size: 12px; }}
  .niche b {{ color: var(--text); margin-left: 4px; }}
  table {{ width: 100%; border-collapse: collapse; background: var(--panel);
    border: 1px solid var(--line); border-radius: 12px; overflow: hidden; }}
  th {{ text-align: left; font-size: 11px; text-transform: uppercase; letter-spacing: .06em;
    color: var(--muted); padding: 10px 12px; border-bottom: 1px solid var(--line);
    position: sticky; top: 0; background: #12151b; }}
  td {{ padding: 11px 12px; border-bottom: 1px solid var(--line); vertical-align: top; }}
  tr:last-child td {{ border-bottom: none; }}
  tr:hover td {{ background: rgba(45,212,191,.04); }}
  .org {{ font-weight: 600; }}
  .subj {{ color: var(--muted); font-size: 12px; margin-top: 3px; }}
  .role {{ color: var(--muted); font-size: 12px; margin-top: 3px; }}
  .niche-cell {{ color: var(--warm); font-size: 12px; white-space: nowrap; }}
  .phone {{ font-variant-numeric: tabular-nums; white-space: nowrap; }}
  .num-cell {{ white-space: nowrap; }}
  a {{ color: var(--accent); text-decoration: none; }}
  a:hover {{ text-decoration: underline; }}
  .src {{ font-size: 12px; }}
  .note {{ margin-top: 18px; color: var(--muted); font-size: 12px; }}
</style>
</head>
<body>
<h1>Демо-база контактов из закупок</h1>
<p class="lead">{esc(source_note)}</p>
<div class="cards">{cards_html}</div>
<div class="niches">{niches}</div>
<table>
<thead><tr>
  <th>Ниша</th><th>Заказчик и предмет</th><th>Контакт</th><th>Почта</th>
  <th>Телефон</th><th>Цена</th><th>Срок</th><th>Источник</th>
</tr></thead>
<tbody>
{''.join(body)}
</tbody>
</table>
<p class="note">Собрано {esc(datetime.now().strftime('%d.%m.%Y %H:%M'))}. Контакты взяты из официальных извещений ЕИС
(44-ФЗ и 223-ФЗ): поле «ответственное должностное лицо» с почтой и телефоном.</p>
</body>
</html>
"""
    path.write_text(html_text, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Демо-база контактов из прогона закупок")
    parser.add_argument("--run", required=True, help="JSON ответа /api/runs/<id>/leads")
    parser.add_argument("--tenders", default="data/tenders.json")
    parser.add_argument("--out-csv", default="Демо-база-закупки.csv")
    parser.add_argument("--out-html", default="")
    parser.add_argument("--note", default="")
    args = parser.parse_args()

    leads = json.loads(Path(args.run).read_text(encoding="utf-8"))
    notices = load_notices(Path(args.tenders))
    rows = build_rows(leads, notices)
    write_csv(rows, Path(args.out_csv))

    s = stats(rows)
    note = args.note or (
        f"Источник: официальные извещения ЕИС. {s['law223']} заказчиков по 223-ФЗ, "
        f"{s['law44']} по 44-ФЗ. Ниши задавались при сборе."
    )
    if args.out_html:
        write_html(rows, Path(args.out_html), note)

    print(f"строк: {len(rows)}")
    print(f"с ФИО: {s['with_person']}, с почтой: {s['with_email']}, "
          f"с телефоном: {s['with_phone']}, с обоими: {s['with_both']}")
    print("ниши: " + ", ".join(f"{n} {c}" for n, c in s["by_niche"]))
    print(f"CSV: {args.out_csv}")
    if args.out_html:
        print(f"HTML: {args.out_html}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
