"""Тесты на статусы «устарел / противоречие» (A2) и доказательства компаний (A3)."""
from __future__ import annotations

import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "webapp"))

import store  # noqa: E402
from leadgen import contact_status as cs  # noqa: E402
from leadgen.models import Channel, Person, Evidence  # noqa: E402
from leadgen.dadata import Party  # noqa: E402
from leadgen.companies import ListSignal  # noqa: E402
from leadgen.resolve import Resolution  # noqa: E402


def main() -> int:
    checks: list[tuple[str, bool]] = []
    tmp = Path(tempfile.mkdtemp(prefix="ls_a2_a3_"))
    orig_db = store.DB_PATH
    store.DB_PATH = tmp / "test.sqlite3"
    try:
        store.init_db()

        print("\n[A2: независимые статусы актуальности и конфликтов]")
        old_ch = Channel(
            kind="email", value="old@acme.ru", source_kind="email_pattern", source_url="",
            guessed=True, strength=1, found_at=(date.today() - timedelta(days=45)).isoformat(),
        )
        checks.append(("freshness_status для просроченного = stale", cs.freshness_status(old_ch) == "stale"))
        fresh_ch = Channel(
            kind="email", value="fresh@acme.ru", source_kind="website", source_url="",
            guessed=False, strength=2, found_at=(date.today() - timedelta(days=5)).isoformat(),
        )
        checks.append(("freshness_status для свежего = fresh", cs.freshness_status(fresh_ch) == "fresh"))

        rid = store.create_run("q", "msk", 1, "warm")
        with store.connect() as conn:
            # 1) Конфликт принадлежности контакта (два разных человека)
            c1 = store.add_contact(
                conn, "phone", "+79991112233", "79991112233",
                check_status="format_ok", ownership_status="confirmed",
                source_kind="website", entity_type="person", entity_id=101, role="owner",
            )
            c2 = store.add_contact(
                conn, "phone", "+79991112233", "79991112233",
                check_status="format_ok", ownership_status="confirmed",
                source_kind="userbot", entity_type="person", entity_id=102, role="owner",
            )
            row = conn.execute("SELECT ownership_status, conflict_note FROM contacts WHERE id = ?", (c1,)).fetchone()
            checks.append(("один и тот же контакт переиспользован", c1 == c2))
            checks.append(("два владельца → ownership_status=conflict", row["ownership_status"] == "conflict"))
            checks.append(("причина конфликта записана", "противоречие" in row["conflict_note"]))

            # 2) Конфликт проверки (format_ok vs invalid)
            ce = store.add_contact(
                conn, "email", "bad@acme.ru", "bad@acme.ru",
                check_status="format_ok", source_kind="website",
            )
            store.add_contact(
                conn, "email", "bad@acme.ru", "bad@acme.ru",
                check_status="invalid", source_kind="dadata_email",
            )
            erow = conn.execute("SELECT check_status, conflict_note FROM contacts WHERE id = ?", (ce,)).fetchone()
            checks.append(("format_ok vs invalid → check_status=conflict", erow["check_status"] == "conflict"))

            # 3) Устаревание по TTL
            old_date = (date.today() - timedelta(days=400)).strftime("%Y-%m-%d %H:%M:%S")
            conn.execute(
                "INSERT INTO contacts (kind, raw_value, value, check_status, ownership_status,"
                " source_kind, first_seen, last_checked) VALUES (?,?,?,?,?,?,?,?)",
                ("email", "stale@acme.ru", "stale@acme.ru", "format_ok", "confirmed", "website", old_date, old_date),
            )
            marked = store.mark_stale_contacts(conn)
            srow = conn.execute("SELECT check_status FROM contacts WHERE value = 'stale@acme.ru'").fetchone()
            checks.append(("mark_stale_contacts пометил устаревший контакт", marked["contacts"] >= 1))
            checks.append(("check_status стал stale", srow["check_status"] == "stale"))

            # 4) person_companies: устарела (actual=0) и конфликт (actual=1 vs actual=0 из разных источников)
            conn.execute("INSERT INTO companies (id, run_id, name) VALUES (1, ?, 'ООО Тест')", (rid,))
            conn.execute("INSERT INTO people (id, company_id, full_name) VALUES (1, 1, 'Петров А.А.')")
            conn.execute("INSERT INTO people (id, company_id, full_name) VALUES (2, 1, 'Сидоров Б.Б.')")
            store.link_person_company(conn, 1, 1, role="Директор", source="egrul", actual=0)
            pc1 = conn.execute("SELECT status FROM person_companies WHERE person_id=1 AND company_id=1").fetchone()
            checks.append(("actual=0 → link status=stale", pc1["status"] == "stale"))

            store.link_person_company(conn, 2, 1, role="Менеджер", source="website", actual=1)
            store.link_person_company(conn, 2, 1, role="Менеджер", source="hh", actual=0)
            pc2 = conn.execute("SELECT status FROM person_companies WHERE person_id=2 AND company_id=1").fetchone()
            checks.append(("конфликт actual между источниками → link status=conflict", pc2["status"] == "conflict"))

        print("\n[A3: доказательства компаний и фактов]")
        run_id = store.create_run("тест", "msk", 1, "warm")
        sig = ListSignal(company="ООО Тест", inn="7707083893", sample_vacancy_url="https://hh.ru/vacancy/123")
        party = Party(
            name="ООО Тест", short_name="ООО Тест", inn="7707083893", ogrn="1027700132195",
            director_name="Иванов Иван Иванович", director_post="Директор", confirmed_by_inn=True,
        )
        comp_ch = Channel(
            kind="phone", value="74951234567", source_kind="website",
            source_url="https://test.ru/contacts", is_valid=True, strength=2,
        )
        cid = store.add_company(
            run_id, sig, None, party=party, company_channels=[comp_ch],
        )
        store.add_news_publication(cid, run_id, "ООО Тест открыла завод", "https://news.ru/1", source="rss")
        person = Person(
            full_name="Иванов Иван Иванович", role="Директор", role_class="decider",
            channels=[Channel(kind="phone", value="79991112233", source_kind="website", source_url="https://test.ru/team", is_valid=True, strength=2)],
            evidence=[Evidence(source_kind="website", url="https://test.ru/team", quote="Иванов")],
        )
        store.add_person(cid, person, Resolution(company=None, person=None, channels=[], score=0.9, verdict="yes", sources_agree=2, reasons=["сайт"]))

        lead = store.get_lead(cid)
        facts = {e["fact"]: e for e in (lead or {}).get("company_evidences", [])}
        checks.append(("в карточке есть company_evidences", len(facts) >= 4))
        checks.append(("доказательство юрлица с ссылкой", "legal_entity" in facts and bool(facts["legal_entity"]["url"])))
        checks.append(("доказательство повода с ссылкой", "trigger" in facts and facts["trigger"]["url"] == "https://hh.ru/vacancy/123"))
        checks.append(("доказательство канала компании", "company_channel" in facts))
        checks.append(("доказательство новости с ссылкой", "news" in facts and facts["news"]["url"] == "https://news.ru/1"))
        checks.append(("у канала человека есть ownership_status=conflict", lead["people"][0]["channels"][0]["ownership_status"] == "conflict"))
    finally:
        store.DB_PATH = orig_db

    failed = [name for name, ok in checks if not ok]
    for name, ok in checks:
        print(f"  {'ok' if ok else 'ФЕЙЛ'}  {name}")
    print(f"\nпроверено {len(checks)}, провалено {len(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
