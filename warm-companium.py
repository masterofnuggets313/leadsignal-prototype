"""Сбор контактов с companium.ru на удалённых машинах.

Зачем через ssh. Сервис закрывает IP капчей после десятка запросов, и один
адрес в это упирается на часы. У сервера другой IP, поэтому сбор идёт там, а
результат складывается в локальный кэш: во время показа прогон читает кэш и в
сеть не ходит вовсе.

Практика: 10 карточек с одного адреса, потом отказ. Поэтому скрипт ходит по
списку машин, с каждой берет сколько дают, откладывает отказ на полчаса и
пробует следующую. За час так набирается 30-40 карточек без ручной работы.

Запуск:
    python warm-companium.py --rotate --minutes 60   # ротация машин
    python warm-companium.py --limit 30              # одна порция с одной машины
    python warm-companium.py --local                 # с этой машины

Скрипт идемпотентен: уже собранные ИНН повторно не запрашиваются.
"""

from __future__ import annotations

import argparse
import base64
import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from leadgen import companium  # noqa: E402

DB = ROOT / "webapp" / "data.sqlite3"
REMOTE_PYTHON = "/opt/leadgen/.venv/bin/python"
HOSTS = ["courier-crm", "golubot"]

# Код, который выполняется на удалённой машине. Самодостаточный: там нет
# нашего пакета, поэтому разбор повторён здесь, а не импортирован.
REMOTE_CODE = r'''
import base64, json, re, sys, time
import requests

MIN_INTERVAL = 4.0
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    "Accept-Language": "ru-RU,ru;q=0.9",
}

def norm(raw):
    d = re.sub(r"\D", "", raw or "")
    if len(d) == 11 and d[0] in "78":
        d = "7" + d[1:]
    elif len(d) == 10:
        d = "7" + d
    return d if len(d) == 11 and d[0] == "7" else ""

def parse(html):
    start = html.find('id="contacts"')
    if start < 0:
        return None
    end = html.find("<section", start)
    chunk = html[start:end if end > 0 else len(html)]
    phones, emails = [], []
    for raw in re.findall(r'href="tel:([^"]+)"', chunk):
        n = norm(raw)
        if n and n not in phones:
            phones.append(n)
    for raw in re.findall(r'href="mailto:([^"?]+)"', chunk):
        a = raw.strip().lower()
        if "@" in a and a not in emails:
            emails.append(a)
    site = ""
    m = re.search(r"Веб-сайт</strong>(.{0,300})", chunk, re.S)
    if m:
        tail = m.group(1)
        dash = tail.find("&mdash;")
        href = re.search(r'href="(https?://[^"]+)"', tail)
        if href and (dash < 0 or href.start() < dash):
            cand = href.group(1)
            if "checko.ru" not in cand and "companium.ru" not in cand:
                site = cand
    return {"phones": phones, "emails": emails, "site": site}

inns = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
last = 0.0
for inn in inns:
    wait = MIN_INTERVAL - (time.time() - last)
    if wait > 0:
        time.sleep(wait)
    last = time.time()
    rec = {"inn": inn, "url": "", "phones": [], "emails": [], "site": "", "note": ""}
    try:
        r = requests.get("https://companium.ru/search", params={"query": inn},
                         headers=HEADERS, timeout=25, allow_redirects=True)
        rec["url"] = str(r.url)
        if r.status_code == 429:
            rec["note"] = "сервис ограничил частоту запросов"
            print("@@@" + json.dumps(rec, ensure_ascii=False), flush=True)
            # Адрес закрыт: продолжать значит тратить время на отказы.
            break
        elif r.status_code >= 400:
            rec["note"] = "сервис ответил %d" % r.status_code
        elif "/id/" not in str(r.url):
            rec["note"] = "компания не найдена в сервисе"
        elif inn not in r.text:
            rec["note"] = "карточка не подтвердила ИНН"
        else:
            data = parse(r.text)
            if data is None:
                rec["note"] = "в карточке нет секции контактов"
            else:
                rec.update(data)
                if not (data["phones"] or data["emails"]):
                    rec["note"] = "контакты не опубликованы"
    except Exception as exc:
        rec["note"] = "сервис недоступен: %s" % type(exc).__name__
    print("@@@" + json.dumps(rec, ensure_ascii=False), flush=True)
'''


def inns_from_db(limit: int = 0, runs: list[int] | None = None) -> list[str]:
    """ИНН тех компаний, у кого телефона ещё нет.

    Порядок не случайный. Сначала реестр: у компании из реестра ФНС телефона
    нет ниоткуда, и без этого шага карточка пустая. Заказчики из извещений уже
    пришли с телефоном ответственного лица, тратить на них лимит сервиса
    бессмысленно.
    """
    if not DB.exists():
        return []
    conn = sqlite3.connect(DB)
    sql = (
        "SELECT c.inn FROM companies c JOIN runs r ON r.id = c.run_id "
        "WHERE c.inn IS NOT NULL AND c.inn <> '' "
        "AND NOT EXISTS (SELECT 1 FROM company_channels cc "
        "                WHERE cc.company_id = c.id AND cc.kind = 'phone') "
    )
    params: list = []
    if runs:
        sql += f"AND c.run_id IN ({','.join('?' * len(runs))}) "
        params.extend(runs)
    sql += "ORDER BY CASE WHEN r.source = 'msp' THEN 0 ELSE 1 END, c.id DESC"
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    seen: set[str] = set()
    values: list[str] = []
    for (inn,) in rows:
        if len(inn) in (10, 12) and inn.isdigit() and inn not in seen:
            seen.add(inn)
            values.append(inn)
    return values[:limit] if limit else values


def pending(inns: list[str]) -> list[str]:
    """Только те, кого ещё нет в кэше или кто попал под отказ."""
    out = []
    for inn in inns:
        card = companium.read_cache(inn)
        if card is None:
            out.append(inn)
        elif not card.has_contacts and card.note in (
            "сервис ограничил частоту запросов",
            "сервис недоступен",
        ):
            out.append(inn)
    return out


def _save(rec: dict) -> bool:
    card = companium.Card(
        inn=rec["inn"],
        url=rec.get("url", ""),
        phones=rec.get("phones") or [],
        emails=rec.get("emails") or [],
        site=rec.get("site", ""),
        note=rec.get("note", ""),
    )
    # Отказ сервиса не кэшируем: иначе одна неудачная порция запомнилась бы
    # на месяц как «контактов нет».
    if "ограничил частоту" in card.note or "недоступен" in card.note:
        return False
    companium.write_cache(card)
    tel = companium.pretty_phone(card.phone()) if card.phone() else "-"
    print(f"    {card.inn}  {tel:<18} {(card.email() or '-'):<32} {card.note}", flush=True)
    return True


def run_burst(host: str, batch: list[str], limit: int) -> tuple[int, bool]:
    """Одна порция на одной машине. Возвращает (сколько сохранено, был ли отказ)."""
    part = batch[:limit]
    if not part:
        return 0, False
    payload = base64.b64encode(json.dumps(part).encode("utf-8")).decode("ascii")
    if host == "local":
        cmd = [sys.executable, "-", payload]
    else:
        cmd = ["ssh", "-o", "ConnectTimeout=20", host, f"{REMOTE_PYTHON} - {payload}"]
    proc = subprocess.run(
        cmd,
        input=REMOTE_CODE,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    saved = 0
    blocked = False
    for line in (proc.stdout or "").splitlines():
        if not line.startswith("@@@"):
            continue
        rec = json.loads(line[3:])
        if "ограничил частоту" in rec.get("note", ""):
            blocked = True
            continue
        if _save(rec):
            saved += 1
    if not (proc.stdout or "").strip():
        detail = (proc.stderr or "").strip().replace("\n", " ")[:160]
        print(f"    {host}: пусто, код {proc.returncode} {detail}", flush=True)
    return saved, blocked


def main() -> int:
    parser = argparse.ArgumentParser(description="Сбор контактов компаний по ИНН")
    parser.add_argument("--limit", type=int, default=0, help="сколько ИНН взять из базы")
    parser.add_argument("--host", default="courier-crm", help="машина для сбора")
    parser.add_argument("--local", action="store_true", help="собирать с этой машины")
    parser.add_argument("--burst", type=int, default=12, help="сколько брать за порцию")
    parser.add_argument("--rotate", action="store_true", help="ходить по списку машин")
    parser.add_argument("--minutes", type=float, default=45, help="потолок времени")
    parser.add_argument("--pause", type=float, default=300, help="пауза между кругами, с")
    parser.add_argument("--run", default="", help="только эти прогоны, через запятую")
    args = parser.parse_args()

    hosts = ["local"] if args.local else (HOSTS if args.rotate else [args.host])
    runs = [int(x) for x in args.run.split(",") if x.strip().isdigit()]
    inns = inns_from_db(args.limit, runs or None)
    todo = pending(inns)
    print(f"в базе {len(inns)} ИНН, к сбору {len(todo)}, машин {len(hosts)}", flush=True)
    if not todo:
        return 0

    started = time.time()
    deadline = started + args.minutes * 60
    total = 0
    round_no = 0
    while todo and time.time() < deadline:
        round_no += 1
        print(f"\nкруг {round_no}, осталось {len(todo)}", flush=True)
        moved = 0
        for host in hosts:
            if not todo or time.time() >= deadline:
                break
            print(f"  {host}", flush=True)
            saved, blocked = run_burst(host, todo, args.burst)
            total += saved
            moved += saved
            if saved:
                # Убираем уже собранные из очереди.
                done = {p.name.replace(".json", "") for p in companium.CACHE_DIR.glob("*.json")}
                todo = [inn for inn in todo if inn not in done]
            if blocked:
                print(f"    {host}: отказ, следующий адрес", flush=True)
        if not moved and time.time() + args.pause >= deadline:
            break
        if todo:
            wait = min(args.pause, max(0.0, deadline - time.time()))
            print(f"  пауза {wait:.0f} с", flush=True)
            time.sleep(wait)

    print(
        f"\nсохранено {total} карточек за {(time.time() - started) / 60:.0f} мин, "
        f"осталось {len(todo)}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
