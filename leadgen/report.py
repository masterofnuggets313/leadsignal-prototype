"""HTML-отчёт по прогону: сводка, таблица контактов, доказательства."""
from __future__ import annotations

import html
from pathlib import Path

from .models import Resolution

CSS = """
:root{--bg:#101216;--surface:#171a20;--text:#e7eaee;--dim:#99a2ad;--faint:#6f7883;
--border:rgba(255,255,255,.10);--accent:#5DCAA5;--danger:#F09595;--warn:#EF9F27;}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.65 -apple-system,
BlinkMacSystemFont,"Segoe UI",Roboto,Arial,sans-serif;-webkit-font-smoothing:antialiased}
.wrap{max-width:1240px;margin:0 auto;padding:36px 28px 80px}
h1{font-size:26px;font-weight:600;letter-spacing:-.01em;margin:0 0 6px}
.sub{color:var(--dim);font-size:14px;margin:0 0 28px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-bottom:28px}
.card{background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:14px 16px}
.card .k{font-size:12px;color:var(--faint);margin-bottom:4px}
.card .v{font-size:24px;font-weight:500;font-variant-numeric:tabular-nums}
table{width:100%;border-collapse:collapse;font-size:13px}
th{text-align:left;font-size:11px;letter-spacing:.05em;text-transform:uppercase;color:var(--faint);
font-weight:500;padding:9px 12px;border-bottom:1px solid rgba(255,255,255,.18);white-space:nowrap}
td{padding:12px;border-bottom:1px solid var(--border);vertical-align:top}
tr:last-child td{border-bottom:none}
.co{font-weight:500}
.role{color:var(--dim);font-size:12px}
.pill{display:inline-block;font-size:11px;padding:2px 8px;border-radius:5px;white-space:nowrap}
.pill.yes{background:rgba(93,202,165,.14);color:var(--accent)}
.pill.unknown{background:rgba(239,159,39,.13);color:var(--warn)}
.pill.no{background:rgba(240,149,149,.11);color:var(--danger)}
.score{font-variant-numeric:tabular-nums;font-weight:500}
.ch{font-family:"SF Mono",Consolas,monospace;font-size:12px;word-break:break-all}
.ch.bad{color:var(--faint);text-decoration:line-through}
.ch.ok{color:var(--accent)}
.ch.guess{color:var(--warn)}
.note{font-size:11px;color:var(--faint);margin-top:3px}
a{color:var(--accent);text-decoration:none}
a:hover{text-decoration:underline}
.ev{font-size:11px;color:var(--faint);max-width:260px;overflow:hidden;text-overflow:ellipsis}
.foot{margin-top:32px;padding-top:16px;border-top:1px solid var(--border);font-size:12px;color:var(--faint)}
.empty{color:var(--faint)}
"""


def _esc(value) -> str:
    return html.escape(str(value or ""))


def _channel_cell(resolution: Resolution) -> str:
    if not resolution.channels:
        return '<span class="empty">нет</span>'
    ordered = sorted(resolution.channels, key=lambda c: (c.guessed, not c.is_valid))
    parts = []
    for channel in ordered[:3]:
        if channel.guessed:
            cls = "guess" if channel.is_valid else "bad"
        else:
            cls = "ok" if channel.is_valid else "bad"
        # Телефон подписывался как «mail», и в отчёте стояло `mail: 74959886868`.
        label = {"telegram": "TG", "phone": "тел.", "email": "mail"}.get(
            channel.kind, channel.kind
        )
        parts.append(
            f'<div class="ch {cls}">{label}: {_esc(channel.value)}</div>'
            f'<div class="note">{_esc(channel.check_note)}</div>'
        )
    rest = len(ordered) - 3
    if rest > 0:
        parts.append(f'<div class="note">ещё {rest}</div>')
    return "".join(parts)


def _evidence_cell(resolution: Resolution) -> str:
    if not resolution.person or not resolution.person.evidence:
        return '<span class="empty">—</span>'
    parts = []
    for evidence in resolution.person.evidence[:3]:
        if evidence.url.startswith("http"):
            parts.append(f'<div class="ev"><a href="{_esc(evidence.url)}" target="_blank" rel="noopener">{_esc(evidence.source_kind)}</a></div>')
        else:
            parts.append(f'<div class="ev">{_esc(evidence.source_kind)}</div>')
    return "".join(parts)


def write_report(resolutions: list[Resolution], path: str | Path, meta: dict | None = None) -> None:
    meta = meta or {}
    total = len(resolutions)
    with_person = sum(1 for r in resolutions if r.person)
    accepted = sum(1 for r in resolutions if r.verdict == "yes")
    with_channel = sum(
        1 for r in resolutions if any(c.is_valid and not c.guessed for c in r.channels)
    )
    with_valid_and_person = sum(
        1
        for r in resolutions
        if r.person and any(c.is_valid and not c.guessed for c in r.channels)
    )
    with_guess = sum(
        1 for r in resolutions if any(c.is_valid and c.guessed for c in r.channels)
    )

    def pct(value: int) -> str:
        return f"{round(value / total * 100)}%" if total else "—"

    rows = []
    for resolution in resolutions:
        person = resolution.person
        rows.append(
            "<tr>"
            f'<td><div class="co">{_esc(resolution.company.name)}</div>'
            f'<div class="note">{_esc(resolution.company.site)}</div></td>'
            f'<td>{_esc(person.full_name) if person else "<span class=\'empty\'>—</span>"}'
            f'<div class="role">{_esc(person.role) if person else ""}</div></td>'
            f'<td class="score">{resolution.score}</td>'
            f'<td><span class="pill {resolution.verdict}">{resolution.verdict}</span></td>'
            f'<td>{_channel_cell(resolution)}</td>'
            f'<td>{_evidence_cell(resolution)}</td>'
            f'<td class="note">{_esc("; ".join(resolution.reasons))}</td>'
            "</tr>"
        )

    body = f"""<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Прототип: прогон по {total} компаниям</title><style>{CSS}</style></head>
<body><div class="wrap">
<h1>Прогон резолва: {total} компаний</h1>
<p class="sub">{_esc(meta.get("segment", ""))} · {_esc(meta.get("timestamp", ""))} · источники: {_esc(meta.get("sources", ""))}</p>
<div class="cards">
<div class="card"><div class="k">компаний обработано</div><div class="v">{total}</div></div>
<div class="card"><div class="k">найден человек</div><div class="v">{with_person} <span class="note">{pct(with_person)}</span></div></div>
<div class="card"><div class="k">score ≥ порога</div><div class="v">{accepted} <span class="note">{pct(accepted)}</span></div></div>
<div class="card"><div class="k">валидный канал</div><div class="v">{with_channel} <span class="note">{pct(with_channel)}</span></div></div>
<div class="card"><div class="k">человек + канал</div><div class="v">{with_valid_and_person} <span class="note">{pct(with_valid_and_person)}</span></div></div>
<div class="card"><div class="k">канал-гипотеза (MX ок)</div><div class="v">{with_guess} <span class="note">{pct(with_guess)}</span></div></div>
</div>
<table><thead><tr>
<th>компания</th><th>человек</th><th>score</th><th>вердикт</th><th>каналы</th><th>источники</th><th>почему</th>
</tr></thead><tbody>{''.join(rows)}</tbody></table>
<div class="foot">Контакт без ссылки на источник не считается найденным. Паттерн почты — гипотеза, а не факт.
Зачёркнутый канал не прошёл проверку.</div>
</div></body></html>"""

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
