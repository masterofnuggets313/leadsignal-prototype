"""Проверки базы вместо повторного сбора.

Смысл: второй прогон по той же компании не должен снова обходить сайт и
дёргать Telegram. Проверяется не «экономия времени», а три вещи, на которых
легко обмануться:

  1. свежесть — старая карточка не считается готовой;
  2. изоляция — копия в новый прогон не меняет карточку прошлого, иначе
     история правок перепишется задним числом;
  3. решения — «не тот», поставленный после прошлого прогона, не возвращается
     вместе с копией.

Работает на временной базе: настоящая `data.sqlite3` не трогается.
"""
from __future__ import annotations

import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "webapp"))

import store  # noqa: E402
from leadgen.companies import ListSignal  # noqa: E402
from leadgen.dadata import Party  # noqa: E402
from leadgen.models import Channel, Evidence, Person, Resolution  # noqa: E402


def fresh_db() -> None:
    store.DB_PATH = Path(tempfile.mkdtemp()) / "base.sqlite3"
    store.init_db()


def make_run(created_at: str, status: str = "done") -> int:
    with store.connect() as conn:
        cur = conn.execute(
            "INSERT INTO runs (query, area, pages, min_strength, status, note, created_at)"
            " VALUES ('тест', 'msk', 1, 'warm', ?, '', ?)",
            (status, created_at),
        )
        return int(cur.lastrowid)


def days_ago(n: int) -> str:
    return (datetime.now() - timedelta(days=n)).strftime("%Y-%m-%d %H:%M:%S")


def seed_company(run_id: int, domain: str = "acme.ru", name: str = "Acme",
                 inn: str = "") -> int:
    """Компания с одним человеком, двумя каналами и контактами компании."""
    signal = ListSignal(company=name, area="Москва", roles=["директор"])
    company_id = store.add_company(
        run_id,
        signal,
        None,
        company_channels=[
            Channel("telegram", "@acme_news", "website", "https://acme.ru", is_valid=True, strength=1),
        ],
    )
    person = Person(
        full_name="Иванов Иван Иванович",
        role="Генеральный директор",
        role_class="decision_maker",
        company=name,
        channels=[
            Channel("telegram", "@ivan", "userbot", "https://t.me/ivan", is_valid=True, strength=1,
                    check_note="совпало ФИО"),
            Channel("email", "i@acme.ru", "email_pattern", "https://acme.ru", is_valid=True, strength=1),
        ],
        evidence=[Evidence(source_kind="egrul", url="https://dadata.ru/x", quote="директор")],
    )
    resolution = Resolution(
        company=None, person=person, channels=person.channels,
        score=0.8, verdict="yes", reasons=["тест"],
    )
    resolution.sources_agree = 2
    store.add_person(company_id, person, resolution)
    # Домен в прототипе приходит из профиля работодателя, а здесь профиля нет —
    # проставляем руками, иначе проверять поиск по домену не на чем.
    with store.connect() as conn:
        conn.execute(
            "UPDATE companies SET domain = ?, inn = ? WHERE id = ?",
            (domain, inn, company_id),
        )
    return company_id


def count(table: str, where: str = "1=1", args: tuple = ()) -> int:
    with store.connect() as conn:
        return conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}", args).fetchone()[0]


def main() -> int:
    checks: list[tuple[str, bool]] = []

    print("[свежесть]")
    fresh_db()
    run = make_run(days_ago(1))
    seed_company(run)
    hit = store.find_reusable("acme.ru", "Acme", ttl_days=14)
    checks.append(("вчерашняя карточка найдена", hit is not None))
    checks.append(("указан прогон-источник", hit and hit["run_id"] == run))
    checks.append(("возраст посчитан", hit and 0.5 < hit["age_days"] < 2.0))
    checks.append(("возраст словами", hit and "дн. назад" in hit["age_text"]))

    fresh_db()
    old_run = make_run(days_ago(40))
    seed_company(old_run)
    checks.append(("сорокадневная не годится для TTL 14", store.find_reusable("acme.ru", "Acme", 14) is None))
    checks.append(("но годится для TTL 60", store.find_reusable("acme.ru", "Acme", 60) is not None))
    checks.append(("TTL 0 выключает переиспользование", store.find_reusable("acme.ru", "Acme", 0) is None))

    print("\n[что не считается готовым]")
    fresh_db()
    running = make_run(days_ago(0), status="running")
    seed_company(running)
    checks.append(("незавершённый прогон не источник", store.find_reusable("acme.ru", "Acme", 14) is None))

    fresh_db()
    failed = make_run(days_ago(0), status="error")
    seed_company(failed)
    checks.append(("упавший прогон не источник", store.find_reusable("acme.ru", "Acme", 14) is None))

    fresh_db()
    empty_run = make_run(days_ago(1))
    empty_signal = ListSignal(company="Пустая", area="Москва")
    empty_id = store.add_company(empty_run, empty_signal, None)
    with store.connect() as conn:
        conn.execute("UPDATE companies SET domain = 'empty.ru' WHERE id = ?", (empty_id,))
    checks.append(("пустая карточка не переиспользуется", store.find_reusable("empty.ru", "Пустая", 14) is None))

    print("\n[поиск по домену и по названию]")
    fresh_db()
    run = make_run(days_ago(2))
    seed_company(run, domain="ACME.RU", name="Acme")
    checks.append(("домен без учёта регистра", store.find_reusable("acme.ru", "", 14) is not None))
    checks.append(("чужой домен не подходит", store.find_reusable("other.ru", "", 14) is None))

    fresh_db()
    run = make_run(days_ago(2))
    seed_company(run, domain="", name="Ромашка")
    checks.append(("без домена ищем по названию", store.find_reusable("", "ромашка", 14) is not None))
    checks.append(("пустые ключи не дают совпадений", store.find_reusable("", "", 14) is None))

    print("\n[копия в новый прогон]")
    fresh_db()
    old_run = make_run(days_ago(2))
    src = seed_company(old_run)
    new_run = make_run(days_ago(0), status="running")
    signal = ListSignal(company="Acme", area="Москва", roles=["продажи"], vacancies=7, total_open=20,
                        trigger_share=0.35, strength="hot", employer_id="42")
    copy_id = store.clone_company(src, new_run, signal, note="из базы: проверено 2 дн. назад")

    checks.append(("копия — другая строка", copy_id != src))
    checks.append(("копия в новом прогоне", count("companies", "id=? AND run_id=?", (copy_id, new_run)) == 1))
    checks.append(("люди скопированы", count("people", "company_id=?", (copy_id,)) == 1))
    checks.append(("каналы скопированы", count("channels", "person_id IN (SELECT id FROM people WHERE company_id=?)", (copy_id,)) == 2))
    checks.append(("контакты компании скопированы", count("company_channels", "company_id=?", (copy_id,)) == 1))
    checks.append(("доказательства скопированы", count("evidence", "person_id IN (SELECT id FROM people WHERE company_id=?)", (copy_id,)) == 1))
    checks.append(("примечание записано", count("companies", "id=? AND reuse_note<>''", (copy_id,)) == 1))

    with store.connect() as conn:
        row = conn.execute("SELECT strength, trigger_vacancies, total_open, employer_id FROM companies WHERE id=?", (copy_id,)).fetchone()
    checks.append(("сигнал взят сегодняшний", row["strength"] == "hot"))
    checks.append(("вакансии сегодняшние", row["trigger_vacancies"] == 7 and row["total_open"] == 20))
    checks.append(("работодатель сегодняшний", row["employer_id"] == "42"))

    print("\n[копия не портит источник]")
    with store.connect() as conn:
        src_row = conn.execute("SELECT run_id, reuse_note, strength FROM companies WHERE id=?", (src,)).fetchone()
    checks.append(("источник остался в своём прогоне", src_row["run_id"] == old_run))
    checks.append(("у источника нет примечания о базе", (src_row["reuse_note"] or "") == ""))
    checks.append(("сигнал источника не переписан", src_row["strength"] == "list"))
    checks.append(("в источнике по-прежнему два канала",
                   count("channels", "person_id IN (SELECT id FROM people WHERE company_id=?)", (src,)) == 2))

    print("\n[решения применяются к копии]")
    fresh_db()
    old_run = make_run(days_ago(2))
    src = seed_company(old_run)
    new_run = make_run(days_ago(0), status="running")
    copy_id = store.clone_company(src, new_run, None, note="из базы")
    store.save_verdict("telegram", "@ivan", "no")
    store.save_verdict("email", "i@acme.ru", "yes")
    removed, promoted = store.apply_verdicts_to_company(copy_id, store.get_verdicts())
    checks.append(("снят один канал", removed == 1))
    checks.append(("подтверждён один", promoted == 1))
    checks.append(("телеграма в копии нет",
                   count("channels", "person_id IN (SELECT id FROM people WHERE company_id=?) AND kind='telegram'", (copy_id,)) == 0))
    checks.append(("почта поднята до силы 2",
                   count("channels", "person_id IN (SELECT id FROM people WHERE company_id=?) AND kind='email' AND strength=2", (copy_id,)) == 1))
    checks.append(("в источнике телеграм остался",
                   count("channels", "person_id IN (SELECT id FROM people WHERE company_id=?) AND kind='telegram'", (src,)) == 1))
    checks.append(("пустой набор решений ничего не трогает",
                   store.apply_verdicts_to_company(copy_id, {}) == (0, 0)))

    print("\n[выдача из базы без сбора]")
    fresh_db()
    r1 = make_run(days_ago(3))
    seed_company(r1, domain="acme.ru", name="Acme")
    seed_company(r1, domain="other.ru", name="Другая")
    # повторная строка того же домена в другом прогоне не должна дать дубль
    r2 = make_run(days_ago(1))
    seed_company(r2, domain="acme.ru", name="Acme")
    with store.connect() as conn:
        # Отрасль проставляем всем снимкам домена: в жизни её копирует
        # переиспользование, а здесь строки созданы напрямую.
        conn.execute("UPDATE companies SET industry = 'digital-агентство' WHERE domain = 'acme.ru'")
        conn.execute("UPDATE companies SET industry = 'фармацевтика' WHERE domain = 'other.ru'")

    rows = store.list_base_companies(limit=10)
    checks.append(("по одной строке на домен", len(rows) == 2))
    checks.append(("самый свежий прогон первым", rows[0]["domain"] == "acme.ru"))
    checks.append(("возраст посчитан", "age_text" in rows[0]))
    checks.append(("контакты посчитаны", rows[0]["contacts"] >= 1))

    only_digital = store.list_base_companies(limit=10, query="digital агентство")
    checks.append(("фильтр по отрасли работает", len(only_digital) == 1 and only_digital[0]["domain"] == "acme.ru"))
    checks.append(("фильтр по нише не находит чужое", store.list_base_companies(limit=10, query="фарма")[0]["domain"] == "other.ru"))
    checks.append(("пустой запрос не фильтрует", len(store.list_base_companies(limit=10, query="")) == 2))
    checks.append(("регистр не важен", len(store.list_base_companies(limit=10, query="ACME")) == 1))
    checks.append(("несовпадающий запрос даёт пусто", store.list_base_companies(limit=10, query="нефтегаз") == []))
    checks.append(("лимит соблюдается", len(store.list_base_companies(limit=1)) == 1))

    empty_run = make_run(days_ago(1))
    empty_signal = ListSignal(company="Пустая", area="Москва")
    empty_id = store.add_company(empty_run, empty_signal, None)
    with store.connect() as conn:
        conn.execute("UPDATE companies SET domain = 'void.ru' WHERE id = ?", (empty_id,))
    checks.append(("пустые карточки не отдаются",
                   all(r["domain"] != "void.ru" for r in store.list_base_companies(limit=10))))

    print("\n[дедупликация на объёме]")
    fresh_db()
    # 300 снимков на 30 доменов: проверяем, что «последний по домену» режется
    # в SQL, а не в Python. Цифра маленькая, но логика та же, что на миллионе.
    import time

    with store.connect() as conn:
        for i in range(10):
            run_id = conn.execute(
                "INSERT INTO runs (query, area, pages, min_strength, status, note, created_at)"
                " VALUES ('объём', 'msk', 1, 'warm', 'done', '', ?)",
                ((datetime.now() - timedelta(days=10 - i)).strftime("%Y-%m-%d %H:%M:%S"),),
            ).lastrowid
            for d in range(30):
                company_id = conn.execute(
                    "INSERT INTO companies (run_id, name, domain, industry)"
                    " VALUES (?,?,?,'digital-агентство')",
                    (run_id, f"Компания {d}", f"site{d}.ru"),
                ).lastrowid
                person_id = conn.execute(
                    "INSERT INTO people (company_id, full_name, role, role_class, score, verdict)"
                    " VALUES (?,?, 'Генеральный директор', 'decision_maker', 0.8, 'yes')",
                    (company_id, f"Директор {d}"),
                ).lastrowid
                conn.execute(
                    "INSERT INTO channels (person_id, kind, value, source_kind, source_url,"
                    " is_valid, guessed, strength) VALUES (?, 'email', ?, 'pattern', '', 1, 0, 1)",
                    (person_id, f"d{d}@site{d}.ru"),
                )

    started = time.time()
    rows = store.list_base_companies(limit=50)
    elapsed = time.time() - started
    checks.append(("по одной строке на домен", len(rows) == 30))
    checks.append(("домены уникальны", len({r["domain"] for r in rows}) == 30))
    checks.append(("выбран самый свежий снимок", all(r["age_days"] < 2 for r in rows)))
    checks.append(("уложились в разумное время", elapsed < 2.0))
    print(f"       (300 снимков, 30 доменов → {len(rows)} строк за {elapsed * 1000:.0f} мс)")

    print("\n[что накоплено в базе]")
    fresh_db()
    r1 = make_run(days_ago(1))
    seed_company(r1, domain="acme.ru", name="Acme")
    r2 = make_run(days_ago(2))
    seed_company(r2, domain="acme.ru", name="Acme")
    r3 = make_run(days_ago(30))
    seed_company(r3, domain="old.ru", name="Old")
    overview = store.base_overview()
    # Три строки в companies, но компаний две: acme.ru попал в базу дважды,
    # потому что прогонов было два. Считать строки значит обещать больше, чем
    # есть, поэтому companies считается по названию, а не по строкам.
    checks.append(("компаний две, а не три строки", overview["companies"] == 2))
    checks.append(("уникальных доменов два", overview["domains"] == 2))
    checks.append(("свежих доменов один", overview["domains_fresh"] == 1))
    checks.append(("подтверждённых контактов нет — сила 1 это не подтверждение",
                   overview["contacts"] == 0))
    checks.append(("вероятные посчитаны отдельно",
                   overview["contacts_probable"] == 2))

    # Ключ карточки в базе. Раньше им был домен, и всё, у кого домена нет,
    # в базу не попадало: заказчики ЕИС и компании из реестра ФНС сайта не
    # имеют. На живой базе это 92 процента накопленного, а «Из базы» показывала
    # 18 доменов из 1411 строк.
    print("\n[ключ базы: ИНН, потом домен, потом название]")
    fresh_db()
    inn_run = make_run(days_ago(2))
    seed_company(inn_run, domain="", name="Ромашка", inn="7701234567")
    seed_company(inn_run, domain="", name="ООО Ромашка", inn="7701234567")
    seed_company(inn_run, domain="", name="Дворец культуры", inn="")
    later_run = make_run(days_ago(1))
    seed_company(later_run, domain="romashka.ru", name="Ромашка", inn="7701234567")
    base = store.list_base_companies(limit=50)
    keys = [c.get("base_key") for c in base]
    checks.append(("карточка без домена в базу попала",
                   any(c["name"] == "Дворец культуры" for c in base)))
    checks.append(("одна карточка на ИНН, а не на название",
                   keys.count("7701234567") == 1))
    checks.append(("по ИНН победил свежий снимок",
                   any(c.get("base_key") == "7701234567"
                       and c["domain"] == "romashka.ru" for c in base)))
    checks.append(("карточка без ИНН и домена ключуется названием",
                   "дворец культуры" in keys))

    # Прогон, переживший падение процесса. Блокировка живет в памяти, поэтому
    # после рестарта строка остается running, и интерфейс опрашивает ее вечно.
    print("\n[прерванный прогон не висит в running]")
    fresh_db()
    stuck = make_run(days_ago(0), status="running")
    finished = make_run(days_ago(1), status="done")
    fixed = store.recover_interrupted_runs()
    with store.connect() as conn:
        stuck_row = conn.execute("SELECT * FROM runs WHERE id = ?", (stuck,)).fetchone()
        done_row = conn.execute("SELECT * FROM runs WHERE id = ?", (finished,)).fetchone()
    checks.append(("прерванный прогон помечен как ошибка", stuck_row["status"] == "error"))
    checks.append(("в заметке сказано, что прогон прерван", "прерван" in stuck_row["note"]))
    checks.append(("время завершения проставлено", bool(stuck_row["finished_at"])))
    checks.append(("завершенный прогон не тронут", done_row["status"] == "done"))
    checks.append(("второй вызов ничего не находит", store.recover_interrupted_runs() == 0))
    checks.append(("всего исправлен один прогон", fixed == 1))

    # Ручные решения. Раньше «не тот» удалял канал только в той карточке, где
    # нажали кнопку: в прошлых прогонах и в «Из базы» он возвращался, и
    # обещание «больше не появится» ломалось на первом же переходе.
    print("\n[ручные решения применяются на чтении]")
    fresh_db()
    verdict_run = make_run(days_ago(1))
    seed_company(verdict_run, domain="verdict.ru", name="Вердикт")
    before = store.list_leads(verdict_run)
    checks.append(("до решения каналов два", before and before[0]["channels_total"] == 2))

    store.save_verdict("telegram", "@ivan", "no")
    after = store.list_leads(verdict_run)
    checks.append(("снятый канал пропал из прогона", after and after[0]["channels_total"] == 1))
    checks.append(("снятый канал не стал лучшим", after and after[0]["best_kind"] == "email"))
    rows = store.export_rows(run_id=verdict_run)
    checks.append(("снятый канал не попал в выгрузку",
                   all("ivan" not in (r["telegram"] or "") for r in rows)))
    base = store.list_base_companies(limit=50)
    checks.append(("снятый канал не попал в базу",
                   all("ivan" not in (c.get("base_key") or "") for c in base)))

    # «Тот» поднимает канал до силы 2. Без пересчета статуса рядом с ручным
    # подтверждением оставалось бы «вероятно», то есть два ответа на один
    # вопрос в одной строке.
    store.save_verdict("email", "i@acme.ru", "yes")
    base = store.list_base_companies(limit=50)
    checks.append(("подтвержденный вручную канал стал проверенным",
                   base and base[0]["contacts_verified"] == 1))
    checks.append(("осталось два канала: снятый ушел, подтвержденный остался",
                   base and base[0]["contacts"] == 1))

    # Подтверждение вручную снимает признак гипотезы. Без этого адрес
    # оставался в колонке «канал-гипотеза» и не поднимал температуру, хотя
    # человек уже открыл страницу и сказал, что адрес верный.
    print("\n[подтверждение вручную снимает гипотезу]")
    fresh_db()
    guess_run = make_run(days_ago(1))
    guess_company = seed_company(guess_run, domain="guess.ru", name="Гипотеза")
    with store.connect() as conn:
        conn.execute(
            "UPDATE channels SET guessed = 1, source_kind = 'email_pattern'"
            " WHERE kind = 'email' AND person_id IN"
            " (SELECT id FROM people WHERE company_id = ?)",
            (guess_company,),
        )
    before = store.list_leads(guess_run)[0]
    checks.append(("до решения почта это гипотеза", before["channels_guess"] == 1))
    store.save_verdict("email", "i@acme.ru", "yes")
    after = store.list_leads(guess_run)[0]
    checks.append(("после решения гипотез не осталось", after["channels_guess"] == 0))
    checks.append(("подтвержденный канал стал проверенным", after["channels_valid"] == 2))

    # Счетчик на кнопке «Из базы» и сама выборка должны отвечать одним числом.
    # Раньше кнопка считала домены и обещала 18 карточек при 543 в выборке.
    print("\n[счетчик базы совпадает с выборкой]")
    fresh_db()
    count_run = make_run(days_ago(1))
    seed_company(count_run, domain="one.ru", name="Первая", inn="7701111111")
    seed_company(count_run, domain="", name="Вторая", inn="7702222222")
    seed_company(count_run, domain="", name="Третья", inn="")
    listed = store.list_base_companies(limit=100)
    checks.append(("счетчик равен числу карточек",
                   store.count_base_companies() == len(listed) == 3))

    # Встроенный lower() в SQLite не понижает кириллицу, поэтому «ПРОФКЛИН»
    # и «Профклин» считались двумя компаниями.
    print("\n[регистр кириллицы не делит компании]")
    fresh_db()
    case_run = make_run(days_ago(1))
    seed_company(case_run, domain="", name="ПРОФКЛИН", inn="")
    seed_company(case_run, domain="", name="Профклин", inn="")
    overview = store.base_overview()
    checks.append(("ПРОФКЛИН и Профклин это одна компания", overview["companies"] == 1))

    # Территория из ЕГРЮЛ. У компании из реестра ФНС сайта нет, город в сигнале
    # это субъект, а точный адрес приходит только из ЕГРЮЛ. Если адрес ЕГРЮЛ не
    # встанет первым в цепочке, карточка покажет область вместо города.
    print("\n[адрес из ЕГРЮЛ сильнее сигнала]")
    fresh_db()
    addr_run = make_run(days_ago(1))
    addr_signal = ListSignal(company="ПИК Клининг", area="Свердловская область",
                             inn="6658582856")
    party = Party(
        inn="6658582856",
        name='ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "ПИК КЛИНИНГ"',
        status="ACTIVE",
        director_name="Лисин Николай Алексеевич",
        director_post="ГЕНЕРАЛЬНЫЙ ДИРЕКТОР",
        address="620036, Свердловская обл, г Екатеринбург, ул Евгения Савкова, д 17Б",
        city="Екатеринбург",
        confirmed_by_inn=True,
    )
    addr_id = store.add_company(addr_run, addr_signal, None, party=party)
    saved = store.get_lead(addr_id)
    checks.append(("адрес взят из ЕГРЮЛ, а не из сигнала",
                   saved["address"].startswith("620036")))
    checks.append(("город Екатеринбург в адресе", "Екатеринбург" in saved["address"]))
    checks.append(("ИНН сохранен", saved["inn"] == "6658582856"))
    checks.append(("директор сохранен", saved["director_name"] == "Лисин Николай Алексеевич"))
    checks.append(("статус сохранен", saved["legal_status"] == "ACTIVE"))
    checks.append(("юрлицо подтверждено по ИНН", saved["entity_confirmed"] == 1))

    without_party = store.add_company(
        addr_run,
        ListSignal(company="Без ЕГРЮЛ", area="Свердловская область"),
        None,
    )
    checks.append(("без ЕГРЮЛ в адрес идет субъект из сигнала",
                   store.get_lead(without_party)["address"] == "Свердловская область"))

    failed_checks = [name for name, ok in checks if not ok]
    for name, ok in checks:
        print(f"  {'ok' if ok else 'ФЕЙЛ'}  {name}")

    print()
    if failed_checks:
        print(f"провалено {len(failed_checks)} из {len(checks)}")
        return 1
    print(f"все проверки пройдены ({len(checks)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
