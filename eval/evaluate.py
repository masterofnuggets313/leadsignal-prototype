#!/usr/bin/env python3
"""Замер качества: что инструмент реально отдаёт и совпадает ли это с правдой.

Два режима, и они отвечают на разные вопросы.

    python eval/evaluate.py --base
        Аудит базы без разметки. Сколько контактов подтверждено, сколько
        гипотез, какое покрытие и свежесть. Отвечает на вопрос «что мы
        отдаём клиенту прямо сейчас».

    python eval/evaluate.py --labels
        Эксперимент с ручной разметкой: precision, recall, coverage,
        freshness по компаниям. Отвечает на вопрос «правильно ли мы находим».

Почему это переписано. Прежний скрипт читал `out/contacts.csv` — выгрузку
старого CLI, а не то, что видит клиент, и считал два показателя. Он не видел
главного: почта `ivanov@company.ru`, собранная по шаблону, считалась таким же
контактом, как найденный в профиле. Отсюда и брались красивые проценты.

Главное различие, которое здесь введено:

- **подтверждён** — канал не гипотеза и проверка прошла: профиль открылся,
  адрес отвечает;
- **гипотеза** — собран по шаблону `фамилия@домен`. `is_valid=1` у такого
  адреса значит только то, что домен принимает почту, а не то, что ящик
  существует. Это разные утверждения, и путать их нельзя;
- **не подтверждён** — найден, но проверка не прошла.
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "webapp"))

import store  # noqa: E402
from leadgen.normalize import translit  # noqa: E402
from leadgen.pipeline import load_config  # noqa: E402

LABELS = BASE / "eval" / "labels.csv"

# Разметка: одна строка на компанию.
# person_public: yes — компания публикует персональный контакт хотя бы одного
# человека; no — не публикует вовсе. Без этой колонки нельзя честно считать
# precision: за отсутствие контакта на сайте, где их не бывает, инструмент
# отвечать не должен.
LABEL_COLUMNS = [
    "company", "domain", "expected_person", "expected_role",
    "expected_channel_kind", "expected_channel_value", "person_public", "note",
]


def tokens(name: str) -> set[str]:
    return {translit(part) for part in (name or "").split() if len(part) >= 3}


def same_person(expected: str, predicted: str) -> bool:
    if not expected or not predicted:
        return False
    return len(tokens(expected) & tokens(predicted)) >= 2


# --------------------------------------------------------------------------
# Режим 1: аудит базы
# --------------------------------------------------------------------------


def channel_breakdown() -> dict:
    """Каналы людей по классам достоверности.

    Три класса, а не два, потому что «проверен» и «существует» — разное.
    """
    with store.connect() as conn:
        rows = conn.execute(
            "SELECT kind, source_kind, guessed, is_valid, strength, COUNT(*)"
            " FROM channels GROUP BY kind, source_kind, guessed, is_valid, strength"
        ).fetchall()
        company_rows = conn.execute(
            "SELECT kind, is_valid, COUNT(*) FROM company_channels"
            " GROUP BY kind, is_valid"
        ).fetchall()

    confirmed = hypothesis = unconfirmed = probable = 0
    by_kind: dict[str, dict[str, int]] = {}
    by_source: dict[str, dict[str, int]] = {}

    for kind, source, guessed, is_valid, strength, count in rows:
        # Границы классов совпадают с contact_status: «подтверждён» — это
        # strength >= 2, то есть проверка вернула «да», а не «может быть».
        # Раньше здесь стояло `is_valid and strength >= 1`, и каналы, у которых
        # совпало только ФИО (strength 1), попадали в «подтверждённые».
        # Именно из-за этого в базе числилось 6 подтверждённых контактов,
        # которых на самом деле не подтверждал никто.
        if guessed:
            cls = "hypothesis"
            hypothesis += count
        elif is_valid and strength >= 2:
            cls = "confirmed"
            confirmed += count
        elif is_valid and strength == 1:
            cls = "probable"
            probable += count
        else:
            cls = "unconfirmed"
            unconfirmed += count
        by_kind.setdefault(kind, {"confirmed": 0, "probable": 0, "hypothesis": 0,
                                  "unconfirmed": 0})[cls] += count
        by_source.setdefault(source or "?", {"confirmed": 0, "probable": 0,
                                             "hypothesis": 0, "unconfirmed": 0})[cls] += count

    return {
        "confirmed": confirmed,
        "probable": probable,
        "hypothesis": hypothesis,
        "unconfirmed": unconfirmed,
        "total": confirmed + probable + hypothesis + unconfirmed,
        "by_kind": by_kind,
        "by_source": by_source,
        "company_channels": [
            {"kind": kind, "valid": bool(valid), "count": count}
            for kind, valid, count in company_rows
        ],
    }


def base_report() -> int:
    store.init_db()
    ttl = int((load_config().get("base") or {}).get("ttl_days", 14))
    companies = store.list_base_companies(limit=5000)
    if not companies:
        print("база пуста")
        return 1

    stats = channel_breakdown()
    with_person = [c for c in companies if c["people"]]
    with_contact = [c for c in companies if c["contacts"]]
    # Свежесть считается по дате контакта, а не по дате прогона. Раньше здесь
    # стоял `age_days` строки прогона, и метрика всегда выходила 100% — она
    # измеряла, когда мы запускались, а не когда проверяли контакты.
    fresh = [c for c in companies
             if c.get("checked_days") is not None and c["checked_days"] <= ttl]
    undated = [c for c in companies if c.get("checked_days") is None]
    tiers = {"Горячий": 0, "Тёплый": 0, "Холодный": 0, "Нет данных": 0}
    for company in companies:
        label = company.get("tier_label") or "Нет данных"
        tiers[label] = tiers.get(label, 0) + 1

    total = stats["total"] or 1
    print("=== АУДИТ БАЗЫ (что отдаётся клиенту) ===")
    print()
    print(f"компаний в выдаче:                 {len(companies)}")
    print(f"  из них с человеком:              {len(with_person)} "
          f"({len(with_person) / len(companies):.0%})")
    print(f"  из них с рабочим каналом:        {len(with_contact)} "
          f"({len(with_contact) / len(companies):.0%})")
    print()
    print("по потенциалу (это первое, что видит клиент):")
    for label in ("Горячий", "Тёплый", "Холодный", "Нет данных"):
        count = tiers.get(label, 0)
        print(f"  {label:12} {count:4}  ({count / len(companies):.0%})")
    print()
    print(f"каналов людей всего:               {stats['total']}")
    print(f"  подтверждено (проверка «да»):    {stats['confirmed']} "
          f"({stats['confirmed'] / total:.1%})")
    print(f"  вероятно (совпало имя):          {stats['probable']} "
          f"({stats['probable'] / total:.1%})")
    print(f"  гипотеза по шаблону:             {stats['hypothesis']} "
          f"({stats['hypothesis'] / total:.1%})")
    print(f"  не подтверждено:                 {stats['unconfirmed']} "
          f"({stats['unconfirmed'] / total:.1%})")
    print()
    print("по видам канала:")
    for kind, counts in sorted(stats["by_kind"].items()):
        print(f"  {kind:10} подтв. {counts['confirmed']:4}, вероятн. "
              f"{counts['probable']:4}, гипотез {counts['hypothesis']:4}, "
              f"не подтв. {counts['unconfirmed']:3}")
    print()
    print("по источнику (видно, какой источник даёт настоящие контакты):")
    for source, counts in sorted(stats["by_source"].items(),
                                 key=lambda kv: -kv[1]["confirmed"]):
        print(f"  {source:16} подтв. {counts['confirmed']:4}, вероятн. "
              f"{counts['probable']:4}, гипотез {counts['hypothesis']:4}, "
              f"не подтв. {counts['unconfirmed']:3}")
    print()
    print(f"свежесть по дате контакта: {len(fresh)} из {len(companies)} "
          f"проверены не позже {ttl} дн. ({len(fresh) / len(companies):.0%})")
    if undated:
        print(f"  без даты (старые записи): {len(undated)} — в свежесть не засчитаны")
    print()
    print("Важное различие: у гипотезы `is_valid=1` значит «домен принимает почту», "
          "а не «ящик существует».")
    print("Считать такие адреса найденными контактами — и есть та ошибка, "
          "из-за которой precision кажется высоким.")
    return 0


# --------------------------------------------------------------------------
# Режим 2: эксперимент с разметкой
# --------------------------------------------------------------------------


def read_labels() -> list[dict]:
    if not LABELS.exists():
        return []
    with LABELS.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def labels_report() -> int:
    store.init_db()
    labels = read_labels()
    if not labels:
        print(f"нет разметки: {LABELS}")
        return 1

    rows = store.export_rows(limit=5000)
    by_domain: dict[str, list] = {}
    by_name: dict[str, list] = {}
    for row in rows:
        if row["domain"]:
            by_domain.setdefault(row["domain"].lower(), []).append(row)
        by_name.setdefault((row["company"] or "").strip().lower(), []).append(row)

    labeled = found_expected = tool_said_person = correct_person = 0
    channel_ok = channel_claimed = covered = no_public = 0

    print(f"{'компания':28} {'ожидалось':22} {'найдено':22} итог")
    print("-" * 92)
    for label in labels:
        company = (label.get("company") or "").strip()
        domain = (label.get("domain") or "").strip().lower()
        expected = (label.get("expected_person") or "").strip()
        expected_value = (label.get("expected_channel_value") or "").strip().lstrip("@").lower()
        public = (label.get("person_public") or "").strip().lower()

        got_rows = by_domain.get(domain) or by_name.get(company.lower()) or []
        got = got_rows[0]["person"] if got_rows else ""
        got_channel = ""
        if got_rows:
            got_channel = (got_rows[0]["telegram"] or got_rows[0]["email"] or "").lstrip("@").lower()

        if public == "no":
            no_public += 1
        if expected:
            labeled += 1
        if got:
            tool_said_person += 1
            covered += 1
        hit = same_person(expected, got)
        if hit:
            correct_person += 1
            found_expected += 1
        if got_channel:
            channel_claimed += 1
        if expected_value and got_channel and expected_value == got_channel:
            channel_ok += 1

        mark = "✓" if hit else ("—" if not got else "✕")
        print(f"{company[:28]:28} {expected[:22] or '—':22} {got[:22] or '—':22} {mark}")

    print()
    if labeled == 0:
        print("нет ни одной заполненной строки — сначала разметьте expected_person")
        print(f"шаблон: {LABELS}")
        return 0

    print(f"размечено компаний:         {labeled}")
    print(f"из них без публичных ЛПР:   {no_public}")
    print(f"инструмент вернул человека: {tool_said_person}")
    print(f"совпало с разметкой:        {correct_person}")
    print()
    if tool_said_person:
        print(f"precision (точность):       {correct_person / tool_said_person:.0%}")
    else:
        print("precision: предсказаний с человеком нет")
    print(f"recall (полнота):           {found_expected / labeled:.0%}")
    print(f"coverage (покрытие):        {covered / len(labels):.0%}")
    if channel_claimed:
        print(f"precision по каналу:        {channel_ok / channel_claimed:.0%}")
    print()
    print("Порог гипотезы из ТЗ: precision ≥ 60% и покрытие ≥ 50%.")
    return 0


def init_sample(limit: int) -> int:
    """Шаблон разметки из текущей базы: что есть, то и размечаем."""
    store.init_db()
    companies = store.list_base_companies(limit=limit)
    if not companies:
        print("база пуста — размечать нечего")
        return 1

    existing = {(r.get("domain") or "").lower() for r in read_labels()}
    rows = []
    for company in companies:
        if company["domain"].lower() in existing:
            continue
        rows.append({
            "company": company["name"],
            "domain": company["domain"],
            "expected_person": "",
            "expected_role": "",
            "expected_channel_kind": "",
            "expected_channel_value": "",
            "person_public": "",
            "note": "заполнить: кто фактически ЛПР и есть ли у него публичный канал",
        })

    if not rows:
        print("все компании из базы уже в разметке")
        return 0

    new_file = not LABELS.exists()
    with LABELS.open("a" if not new_file else "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=LABEL_COLUMNS)
        if new_file:
            writer.writeheader()
        writer.writerows(rows)

    print(f"добавлено строк: {len(rows)} → {LABELS}")
    print("Заполните expected_person, expected_channel_kind/value и person_public (yes/no).")
    print("person_public=no значит «компания не публикует персональных контактов» —")
    print("такие строки не портят precision, но нужны для честного coverage.")
    return 0


# --------------------------------------------------------------------------
# Режим 3: живая проверка людей
# --------------------------------------------------------------------------


def verify_people(limit: int = 0) -> int:
    """Перепроверить каждого найденного человека по его же доказательству.

    Вопрос простой: фамилия человека есть на той странице, откуда он взят?
    Если нет — это не «неточность», а выдумка, и такой лид нельзя отдавать.

    Проверка независима от пайплайна: страница скачивается заново, текстовый
    поиск делается здесь. Поэтому она ловит и ошибки экстрактора, и случаи,
    когда страница с тех пор изменилась.
    """
    from leadgen.sources import fetch

    store.init_db()
    with store.connect() as conn:
        rows = conn.execute(
            "SELECT p.full_name, p.role, c.name, c.domain,"
            "  (SELECT group_concat(e.url, '|') FROM evidence e WHERE e.person_id = p.id) urls"
            " FROM people p JOIN companies c ON p.company_id = c.id"
            " ORDER BY p.id"
        ).fetchall()

    seen: set[tuple[str, str]] = set()
    people = []
    for full_name, role, company, domain, urls in rows:
        key = ((domain or "").lower(), (full_name or "").strip().lower())
        if key in seen:
            continue
        seen.add(key)
        people.append((full_name, role, company, domain, urls or ""))

    if limit:
        people = people[:limit]

    confirmed = unreachable = not_on_page = registry_only = 0
    details = []

    # Сервис ФНС и карточки реестра отдают 200, но имя директора рисуется
    # скриптом: по HTML его не проверить. Такие ссылки считаются отдельно,
    # иначе они выглядят как «страница не подтверждает человека».
    def is_registry(url: str) -> bool:
        return "dadata.ru" in url or "egrul.nalog.ru" in url

    for full_name, role, company, domain, urls in people:
        pages = [u for u in urls.split("|") if u.startswith(("http://", "https://"))]
        site_pages = [u for u in pages if not is_registry(u)]
        if not site_pages:
            registry_only += 1
            details.append((company, full_name, "только реестр, HTML не проверить", ""))
            continue

        # Проверяем не «фамилию», а имя целиком: в «Ушаков Александр
        # Александрович» последний токен — отчество, и поиск по нему даёт
        # ложное «фамилии нет на странице». Требуем два значимых слова из
        # трёх: этого хватает, чтобы не спутать с однофамильцем, и не ломается,
        # когда вёрстка разрывает ФИО между блоками.
        parts = [p.lower() for p in (full_name or "").split() if len(p) >= 4]
        need = min(2, len(parts))
        found_on = ""
        reachable = False
        for url in site_pages:
            page = fetch(url, timeout=10, allow_render=False)
            if page is None or not page.ok:
                continue
            reachable = True
            text = page.text.lower()
            if parts and sum(1 for part in parts if part in text) >= need:
                found_on = url
                break

        if found_on:
            confirmed += 1
            details.append((company, full_name, "подтверждён", found_on[:40]))
        elif reachable:
            not_on_page += 1
            details.append((company, full_name, "фамилии нет на странице", site_pages[0][:40]))
        else:
            unreachable += 1
            details.append((company, full_name, "страница недоступна", site_pages[0][:40]))

    total = len(people) or 1
    print("=== ПРОВЕРКА ЛЮДЕЙ ПО ИХ ЖЕ ДОКАЗАТЕЛЬСТВАМ ===")
    print()
    for company, full_name, verdict, url in details:
        print(f"  {company[:24]:24} {full_name[:28]:28} {verdict}")
    print()
    print(f"проверено людей:              {len(people)}")
    print(f"  подтверждён:                {confirmed} ({confirmed / total:.0%})")
    print(f"  фамилии нет на странице:    {not_on_page} ({not_on_page / total:.0%})")
    print(f"  страница недоступна:        {unreachable} ({unreachable / total:.0%})")
    print(f"  только реестр (DaData):     {registry_only} ({registry_only / total:.0%})")
    print()
    print("«Только реестр» — человек взят из ЕГРЮЛ, а карточка DaData рисуется")
    print("скриптом: проверить её по HTML нельзя. Для клиента это значит, что")
    print("ссылка-доказательство не открывается — и это надо чинить отдельно.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Замер качества лидогенерации")
    parser.add_argument("--base", action="store_true", help="аудит базы без разметки")
    parser.add_argument("--labels", action="store_true", help="замер по ручной разметке")
    parser.add_argument("--verify", action="store_true", help="перепроверить людей по их доказательствам")
    parser.add_argument("--limit", type=int, default=0, help="ограничить число проверок")
    parser.add_argument("--init-sample", type=int, metavar="N",
                        help="добавить N компаний из базы в шаблон разметки")
    args = parser.parse_args()

    if args.init_sample:
        return init_sample(args.init_sample)
    if args.labels:
        return labels_report()
    if args.verify:
        return verify_people(args.limit)
    return base_report()


if __name__ == "__main__":
    raise SystemExit(main())
