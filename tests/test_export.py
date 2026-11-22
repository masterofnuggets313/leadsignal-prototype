"""Проверки выгрузки базы: строка — человек, колонки — каналы.

Главное, что здесь фиксируется, — накопление. База не должна быть журналом
прогонов: если первый прогон нашёл человека, а пятый по тому же домену не
нашёл никого, клиент обязан получить найденного. Иначе «база наполняется»
превращается в «база показывает последний прогон».

Второе — честность колонок. Гипотеза по шаблону адреса (`ivanov@company.ru`,
собранная из ФИО и домена) не имеет права стоять в колонке «Email» рядом с
настоящей почтой со страницы: клиент отправит письмо в никуда и решит, что
инструмент врёт.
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
from leadgen.models import Channel, Evidence, Person, Resolution  # noqa: E402


def fresh_db() -> None:
    store.DB_PATH = Path(tempfile.mkdtemp()) / "export.sqlite3"
    store.init_db()


def make_run(days_ago: int = 0, status: str = "done") -> int:
    with store.connect() as conn:
        cur = conn.execute(
            "INSERT INTO runs (query, area, pages, min_strength, status, note, created_at)"
            " VALUES (?,?,?,?,?,?,?)",
            ("тест", "msk", 1, "warm", status, "",
             (datetime.now() - timedelta(days=days_ago)).isoformat(timespec="seconds")),
        )
        return int(cur.lastrowid)


def seed(run_id: int, name: str, domain: str, people: list[tuple[str, str, list[Channel]]],
         company_channels: list[Channel] | None = None) -> int:
    with store.connect() as conn:
        cur = conn.execute(
            "INSERT INTO companies (run_id, name, domain) VALUES (?,?,?)",
            (run_id, name, domain),
        )
        company_id = int(cur.lastrowid)

    for full_name, role, channels in people:
        person = Person(full_name=full_name, role=role, role_class="decision_maker",
                        channels=channels,
                        evidence=[Evidence("site", f"https://{domain}/team", "команда")])
        resolution = Resolution(company=None, person=person, channels=channels,
                                score=0.72, verdict="yes", sources_agree=2)
        store.add_person(company_id, person, resolution)

    for channel in company_channels or []:
        with store.connect() as conn:
            conn.execute(
                "INSERT INTO company_channels (company_id, kind, value, source_kind,"
                " source_url, is_valid, strength, check_note) VALUES (?,?,?,?,?,?,?,?)",
                (company_id, channel.kind, channel.value, channel.source_kind,
                 channel.source_url, 1 if channel.is_valid else 0, channel.strength,
                 channel.check_note),
            )
    return company_id


def channel(kind: str, value: str, guessed: bool = False) -> Channel:
    return Channel(kind=kind, value=value, source_kind="site",
                   source_url="https://acme.ru/team", is_valid=True,
                   guessed=guessed, strength=2, check_note="проверено")


def main() -> int:
    checks: list[tuple[str, bool]] = []

    # --- накопление -------------------------------------------------------
    fresh_db()
    old = make_run(days_ago=10)
    seed(old, "Acme", "acme.ru", [("Иван Петров", "директор", [channel("telegram", "@petrov")])])

    new = make_run(days_ago=1)
    seed(new, "Acme", "acme.ru", [])  # прогон ничего не нашёл

    rows = store.export_rows(limit=50)
    checks.append(("домен один в выдаче", len(rows) == 1))
    checks.append(("человек из старого прогона не потерян",
                   rows and rows[0]["person"] == "Иван Петров"))
    checks.append(("телеграм сохранён", rows and rows[0]["telegram"] == "@petrov"))

    # --- свежий прогон важнее старого по оценке ---------------------------
    fresh_db()
    r1 = make_run(days_ago=10)
    seed(r1, "Acme", "acme.ru", [("Иван Петров", "директор", [channel("telegram", "@old")])])
    r2 = make_run(days_ago=1)
    seed(r2, "Acme", "acme.ru", [("Иван Петров", "гендиректор", [channel("telegram", "@new")])])

    rows = store.export_rows(limit=50)
    checks.append(("человек не дублируется", len(rows) == 1))
    checks.append(("побеждает запись с большим score",
                   rows and rows[0]["role"] == "гендиректор"))
    checks.append(("канал из свежей записи", rows and rows[0]["telegram"] == "@new"))

    # --- гипотезы не выдаются за контакты --------------------------------
    fresh_db()
    run = make_run()
    seed(run, "Beta", "beta.ru", [
        ("Мария Сидорова", "директор", [
            channel("telegram", "@sid"),
            channel("email", "m.sidorova@beta.ru", guessed=True),
        ])
    ])
    rows = store.export_rows(limit=50)
    checks.append(("настоящий телеграм в колонке Telegram", rows and rows[0]["telegram"] == "@sid"))
    checks.append(("гипотеза не попала в колонку Email", rows and rows[0]["email"] == ""))
    checks.append(("гипотеза видна отдельно",
                   rows and "m.sidorova@beta.ru" in rows[0]["other_channels"]))

    # --- компания без людей остаётся точкой входа ------------------------
    fresh_db()
    run = make_run()
    seed(run, "Gamma", "gamma.ru", [],
         [channel("email", "sales@gamma.ru"), channel("telegram", "@gamma")])
    rows = store.export_rows(limit=50)
    checks.append(("компания без ЛПР в выдаче", len(rows) == 1))
    checks.append(("почта компании на месте", rows and rows[0]["email"] == "sales@gamma.ru"))
    checks.append(("ФИО пустое", rows and rows[0]["person"] == ""))
    checks.append(("причина названа", rows and "ЛПР не найден" in rows[0]["note"]))

    # --- пустая база ------------------------------------------------------
    fresh_db()
    checks.append(("пустая база — пустая выдача", store.export_rows(limit=10) == []))

    # --- отбор по нише ----------------------------------------------------
    fresh_db()
    run = make_run()
    seed(run, "СтройМонтаж", "stroy.ru", [("Пётр Строев", "директор", [channel("telegram", "@p")])])
    seed(run, "МедЦентр", "med.ru", [("Анна Лекарева", "директор", [channel("telegram", "@a")])])
    rows = store.export_rows(query="строй", limit=10)
    checks.append(("запрос сужает выдачу", len(rows) == 1))
    checks.append(("в выдаче нужная компания", rows and rows[0]["company"] == "СтройМонтаж"))

    # --- телефон в выгрузке и температура в первой колонке ----------------
    fresh_db()
    run = make_run()
    seed(run, "Delta", "delta.ru", [
        ("Олег Директоров", "коммерческий директор", [
            channel("phone", "79037708749"),
            channel("email", "o.d@delta.ru", guessed=True),
        ])
    ])
    rows = store.export_rows(limit=50)
    checks.append(("телефон попал в колонку «Телефон»",
                   rows and rows[0]["phone"] == "79037708749"))
    checks.append(("номер в выгрузке в машинном виде, без пробелов",
                   rows and rows[0]["phone"].isdigit()))
    checks.append(("потенциал стоит первой колонкой",
                   store.EXPORT_COLUMNS[0][0] == "tier"))
    checks.append(("приоритет — числом",
                   rows and isinstance(rows[0]["priority"], int)))
    checks.append(("горячий выше холодного",
                   rows and rows[0]["tier"] == "Горячий"))

    # --- компания без ЛПР с корпоративным телефоном -----------------------
    fresh_db()
    run = make_run()
    seed(run, "Epsilon", "epsilon.ru", [],
         [channel("phone", "74951234567")])
    rows = store.export_rows(limit=50)
    checks.append(("телефон компании в выгрузке",
                   rows and rows[0]["company_phone"] == "74951234567"))
    checks.append(("компания без ЛПР не пустая",
                   rows and rows[0]["tier"] in ("Тёплый", "Горячий")))

    # --- заказчики без домена: выгрузка одного прогона --------------------
    # Закупки ломают доменную модель: у заказчика из извещения сайта нет.
    # Раньше такая компания не попадала в выгрузку вовсе, а если бы попала,
    # все заказчики слиплись бы в одну карточку с пустым доменом.
    fresh_db()
    run = make_run()
    seed(run, "Тюменский агропедколледж", "",
         [("Хапикова Раися Салиховна", "контрактный управляющий",
           [channel("email", "kurtyur@yandex.ru"), channel("phone", "73452456789")])])
    seed(run, "Дворец культуры", "",
         [("Троицкий В.С.", "ответственное лицо по закупке",
           [channel("email", "TroitskiyVS@mosreg.ru")])])
    other = make_run(days_ago=3)
    seed(other, "Peleton", "peleton.ru", [("Игорь Пелетонов", "директор",
                                           [channel("telegram", "@pel")])])

    rows = store.export_rows(limit=50, run_id=run)
    checks.append(("выгрузка по прогону берёт только его компании", len(rows) == 2))
    checks.append(("чужая компания из другого прогона не попала",
                   all(r["company"] != "Peleton" for r in rows)))
    checks.append(("заказчики без домена не слиплись в одну строку",
                   len({r["company"] for r in rows}) == 2))
    checks.append(("почта заказчика в выгрузке",
                   any(r["email"] == "kurtyur@yandex.ru" for r in rows)))
    checks.append(("телефон заказчика в выгрузке",
                   any(r["phone"] == "73452456789" for r in rows)))
    checks.append(("ФИО из извещения на месте",
                   any(r["person"] == "Троицкий В.С." for r in rows)))

    rows = store.export_rows(limit=50, run_id=other)
    checks.append(("прогон с доменами выгружается по своему id",
                   len(rows) == 1 and rows[0]["company"] == "Peleton"))

    rows = store.export_rows(limit=50)
    # Раньше база отдавала только компании с доменом, и заказчик из закупки
    # в неё не попадал: домена у него нет по природе. Ключ карточки теперь
    # ИНН, потом домен, потом название, поэтому в базе видны оба.
    checks.append(("накопленная база видит заказчика без домена",
                   any(r["company"] == "Дворец культуры" for r in rows)))
    checks.append(("накопленная база видит компанию с доменом",
                   any(r["company"] == "Peleton" for r in rows)))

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
