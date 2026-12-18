"""Проверки модели данных ТЗ: PersonCompany, Contact, Evidence, Source, Job."""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "webapp"))

import store  # noqa: E402
from leadgen.models import Channel, Person, Resolution  # noqa: E402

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
    store.DB_PATH = Path(tempfile.mkdtemp()) / "model.sqlite3"
    store.init_db()

    with store.connect() as conn:
        cur = conn.execute(
            "INSERT INTO runs (query, area, pages, min_strength, status, note, created_at)"
            " VALUES ('', 'msk', 1, 'warm', 'done', 'test', datetime('now'))"
        )
        run_id = int(cur.lastrowid)
        ids = []
        for name, domain in (("ООО Альфа", "alfa.ru"), ("ООО Бета", "beta.ru")):
            cur = conn.execute(
                "INSERT INTO companies (run_id, name, domain, inn) VALUES (?,?,?,?)",
                (run_id, name, domain, ""),
            )
            ids.append(int(cur.lastrowid))
    company1, company2 = ids

    # 1. Человек: связь с компанией, контакты, доказательства.
    channel = Channel(kind="phone", value="+79991234567", source_kind="website",
                      source_url="https://alfa.ru/contacts", is_valid=True, strength=2)
    person = Person(full_name="Иван Петров", role="Генеральный директор",
                    role_class="decision_maker", channels=[channel])
    resolution = Resolution(company=None, person=person, channels=[channel],
                            score=0.72, verdict="yes", sources_agree=1)
    person_id = store.add_person(company1, person, resolution)

    with store.connect() as conn:
        link = conn.execute(
            "SELECT * FROM person_companies WHERE person_id = ? AND company_id = ?",
            (person_id, company1),
        ).fetchone()
        truthy(link is not None, "связь человек↔компания создана")
        eq(link["actual"], 1, "связь актуальна")

        contact = conn.execute(
            "SELECT * FROM contacts WHERE kind = 'phone' AND value = '+79991234567'"
        ).fetchone()
        truthy(contact is not None, "контакт создан как самостоятельная сущность")
        eq(contact["check_status"], "format_ok", "статус проверки контакта проставлен")
        eq(contact["ownership_status"], "confirmed", "принадлежность подтверждена (не догадка)")
        links = conn.execute(
            "SELECT * FROM contact_links WHERE contact_id = ?", (contact["id"],)
        ).fetchall()
        truthy(any(l["entity_type"] == "person" and l["entity_id"] == person_id for l in links),
               "контакт связан с человеком")

    # 2. Один человек — несколько компаний (многие-ко-многим).
    with store.connect() as conn:
        store.link_person_company(conn, person_id, company2, role="Советник", link_type="works",
                                  source="test", confidence=0.5)
        count = conn.execute(
            "SELECT COUNT(*) AS n FROM person_companies WHERE person_id = ?", (person_id,)
        ).fetchone()["n"]
        eq(count, 2, "человек связан с двумя компаниями")

    # 3. Один контакт — несколько сущностей (общий номер компании и человека).
    with store.connect() as conn:
        cid = store.add_contact(conn, "phone", "+79991234567", "+79991234567",
                                check_status="format_ok", ownership_status="confirmed",
                                source_kind="website", entity_type="company",
                                entity_id=company1, role="company")
        same = conn.execute(
            "SELECT id FROM contacts WHERE kind = 'phone' AND value = '+79991234567'"
        ).fetchone()
        eq(cid, same["id"], "тот же номер — одна строка контакта")
        links = conn.execute(
            "SELECT entity_type FROM contact_links WHERE contact_id = ?", (cid,)
        ).fetchall()
        eq(len(links), 2, "контакт связан и с человеком, и с компанией")

    # 4. Доказательство с датами и основанием.
    with store.connect() as conn:
        ev_id = store.add_evidence(conn, "person", person_id, fact="role",
                                   source_name="website", source_type="site",
                                   url="https://alfa.ru/team", quote="Петров И.И. — директор",
                                   method="crawl", match_basis="ФИО + должность",
                                   reliability="confirmed")
        ev = conn.execute("SELECT * FROM evidences WHERE id = ?", (ev_id,)).fetchone()
        eq(ev["fact"], "role", "факт доказательства сохранён")
        eq(ev["match_basis"], "ФИО + должность", "основание сопоставления сохранено")
        truthy(ev["received_at"], "дата получения проставлена")

    # 5. Реестр источников и статистика обращений.
    store.seed_sources()
    sources = {s["name"]: s for s in store.list_sources()}
    truthy("dadata" in sources and "firecrawl" in sources, "реестр источников заполнен")
    eq(sources["vk"]["status"], "needs_key", "VK помечен как требующий ключ")
    store.note_source_call("firecrawl", ok=True, ms=120)
    store.note_source_call("firecrawl", ok=False, ms=80)
    after = {s["name"]: s for s in store.list_sources()}["firecrawl"]
    eq(after["calls"], 2, "вызовы источника учтены")
    eq(after["errors"], 1, "ошибки источника учтены")

    # 6. Задания обработки: создать → взять → завершить.
    job_id = store.create_job(run_id, "ООО Альфа", company_key="name:оооальфа")
    claimed = store.claim_next_job("test-worker")
    truthy(claimed is not None, "задание взято в работу")
    eq(claimed["id"], job_id, "взято именно созданное задание")
    eq(claimed["stage"], "running", "статус — running")
    eq(claimed["attempts"], 1, "попытка учтена")
    store.finish_job(job_id, "done")
    jobs = store.list_jobs(run_id)
    eq(jobs[0]["stage"], "done", "задание завершено")
    eq(store.claim_next_job("test-worker"), None, "повторно завершённое не берётся")

    print(f"\nвсе проверки пройдены ({checks})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
