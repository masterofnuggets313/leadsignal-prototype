"""Ссылки в «Доказательствах» должны открываться.

История дефекта: ссылка на ЕГРЮЛ собиралась как `https://dadata.ru/<ИНН>`.
Такого адреса у DaData нет, страница отдает 404. Внешне доказательство
выглядело проверяемым: есть источник, есть ИНН, есть кликабельная ссылка.
Проверить его было нельзя, и первый же вопрос работодателя «а что по ссылке»
ломал всю карточку.

Правило, которое здесь закрепляется: ссылка ведет только туда, где данные
правда видны. Для ЕГРЮЛ это официальный сервис ФНС, а ИНН показывается
цитатой, потому что прямого адреса карточки там нет.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "webapp"))

import store  # noqa: E402
from leadgen.dadata import Party  # noqa: E402
from leadgen.providers import EGRUL_SEARCH_URL, DadataProvider  # noqa: E402


def fresh_db() -> None:
    store.DB_PATH = Path(tempfile.mkdtemp()) / "evidence.sqlite3"
    store.init_db()
    with store.connect() as conn:
        conn.execute(
            "INSERT INTO runs (id, query, area, pages, min_strength, status, created_at)"
            " VALUES (1,'тест','msk',1,'weak','done','2026-11-21T10:00:00')"
        )


def seed_company(evidence: list[tuple[str, str, str]]) -> int:
    with store.connect() as conn:
        cur = conn.execute(
            "INSERT INTO companies (run_id, name, domain, inn) VALUES (1,?,?,?)",
            ("Red Collar", "redcollar.ru", "3663116703"),
        )
        company_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO people (company_id, full_name, role, role_class, score,"
            " verdict, sources_agree, reasons) VALUES (?,?,?,?,?,?,?,?)",
            (company_id, "Ломов Денис Александрович", "директор", "decision_maker",
             0.84, "yes", 2, ""),
        )
        person_id = int(cur.lastrowid)
        for kind, url, quote in evidence:
            conn.execute(
                "INSERT INTO evidence (person_id, source_kind, url, quote) VALUES (?,?,?,?)",
                (person_id, kind, url, quote),
            )
    return company_id


def main() -> int:
    checks: list[tuple[str, bool]] = []

    print("\n[ссылка источника ЕГРЮЛ]")
    url = DadataProvider().source_url(Party(inn="3663116703", name="ООО РЕД КОЛЛАР"))
    checks.append(("ссылка не собирается из ИНН", url != "https://dadata.ru/3663116703"))
    checks.append(("ссылка ведет на сервис ФНС", url == EGRUL_SEARCH_URL))
    checks.append(("хост официальный", url.startswith("https://egrul.nalog.ru/")))
    checks.append(("ИНН в адресе не подставляется", "3663116703" not in url))

    print("\n[старые ссылки в базе чинятся при старте]")
    fresh_db()
    company_id = seed_company([
        ("egrul", "https://dadata.ru/3663116703", "ИНН 3663116703, ГЕНЕРАЛЬНЫЙ ДИРЕКТОР"),
        ("website", "https://redcollar.ru/about", "Ломов Денис, генеральный директор"),
    ])
    with store.connect() as conn:
        before = conn.execute(
            "SELECT COUNT(*) FROM evidence WHERE url LIKE '%dadata.ru/%'"
        ).fetchone()[0]
    checks.append(("до миграции битая ссылка есть", before == 1))

    store.init_db()  # повторный старт приложения
    with store.connect() as conn:
        rows = conn.execute("SELECT source_kind, url, quote FROM evidence").fetchall()
    after = {row["source_kind"]: (row["url"], row["quote"]) for row in rows}
    checks.append(("битых ссылок не осталось", "dadata.ru" not in after["egrul"][0]))
    checks.append(("ссылка ЕГРЮЛ заменена", after["egrul"][0] == EGRUL_SEARCH_URL))
    checks.append(("цитата с ИНН сохранена", "3663116703" in after["egrul"][1]))
    checks.append(("ссылка сайта не тронута",
                   after["website"][0] == "https://redcollar.ru/about"))

    print("\n[миграция повторяемая]")
    store.init_db()
    with store.connect() as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM evidence WHERE url = ?", (EGRUL_SEARCH_URL,)
        ).fetchone()[0]
    checks.append(("вторая миграция ничего не портит", count == 1))

    print("\n[карточка отдает исправленную ссылку]")
    card = store.get_lead(company_id)
    evidence = card["people"][0]["evidence"]
    egrul = [e for e in evidence if e["source_kind"] == "egrul"]
    checks.append(("доказательство ЕГРЮЛ на месте", len(egrul) == 1))
    checks.append(("в карточке ссылка ФНС", egrul[0]["url"] == EGRUL_SEARCH_URL))
    checks.append(("в карточке есть цитата", "ГЕНЕРАЛЬНЫЙ ДИРЕКТОР" in egrul[0]["quote"]))
    checks.append(("битой ссылки в карточке нет",
                   all("dadata.ru/" not in (e["url"] or "") for e in evidence)))

    print("\n[чужие источники миграция не задевает]")
    fresh_db()
    seed_company([("userbot", "https://t.me/Denis_Lomovtsev", "совпало ФИО")])
    store.init_db()
    card = store.get_lead(1)
    checks.append(("ссылка Telegram на месте",
                   card["people"][0]["evidence"][0]["url"] == "https://t.me/Denis_Lomovtsev"))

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
    raise SystemExit(main())
