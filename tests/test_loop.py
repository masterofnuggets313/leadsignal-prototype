"""Сквозная проверка петли подтверждения: от клика до базы.

Здесь проверяется то, что нельзя проверить в `test_verdicts.py`: решение
человека действительно доезжает до карточки. Один раз уже вышло так, что
фильтрация каналов применялась к списку `resolution.channels`, а в базу
каналы писались из `person.channels` — то есть «не тот» исчезал из ответа
функции и оставался в интерфейсе. Тест ловит именно это.

Работает на временной базе: настоящая `data.sqlite3` не трогается.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "webapp"))

import store  # noqa: E402
from leadgen.companies import ListSignal  # noqa: E402
from leadgen.models import Channel, Person, Resolution  # noqa: E402
from leadgen.resolve import score_person, verdict_for  # noqa: E402
from leadgen.verdicts import apply_to_resolution, key  # noqa: E402


def fresh_db() -> None:
    store.DB_PATH = Path(tempfile.mkdtemp()) / "loop.sqlite3"
    store.init_db()


def make_run() -> int:
    with store.connect() as conn:
        cur = conn.execute(
            "INSERT INTO runs (query, area, pages, min_strength, status, created_at)"
            " VALUES ('тест', 'msk', 1, 'warm', 'done', '2026-01-01 00:00:00')"
        )
        return int(cur.lastrowid)


def stored_channels(company_id: int) -> list[tuple[str, str, int, str]]:
    with store.connect() as conn:
        rows = conn.execute(
            "SELECT ch.kind, ch.value, ch.strength, ch.check_note FROM channels ch"
            " JOIN people p ON ch.person_id = p.id WHERE p.company_id = ?",
            (company_id,),
        ).fetchall()
    return [(r["kind"], r["value"], r["strength"], r["check_note"]) for r in rows]


def last_reasons() -> str:
    with store.connect() as conn:
        row = conn.execute("SELECT reasons FROM people ORDER BY id DESC LIMIT 1").fetchone()
    return (row["reasons"] if row else "") or ""


def run_company(
    verdicts: dict[tuple[str, str], str],
    cfg: dict,
    channels: list[Channel] | None = None,
) -> list[tuple[str, str, int, str]]:
    """Прогон одной компании ровно так, как это делает runner.collect."""
    run_id = make_run()
    signal = ListSignal(company="Тест", area="Москва", roles=["директор"])
    company_id = store.add_company(run_id, signal, None)

    person = Person(
        full_name="Шуляк Сергей Александрович",
        role="Генеральный директор",
        role_class="decision_maker",
        company="Тест",
        channels=channels if channels is not None else [
            Channel("telegram", "@Sergey_Shulyak", "userbot", "https://t.me/Sergey_Shulyak",
                    is_valid=True, strength=1, check_note="совпало ФИО"),
            Channel("email", "s@test.ru", "pattern", "https://test.ru", strength=1),
        ],
    )
    score, agree, reasons = score_person(person, cfg)
    resolution = Resolution(
        company=None, person=person, channels=person.channels,
        score=score, verdict=verdict_for(score, cfg), reasons=reasons,
    )
    resolution.sources_agree = agree

    # --- ровно этот вызов живёт в runner.py ---
    apply_to_resolution(resolution, verdicts, cfg)
    # -----------------------------------------

    store.add_person(company_id, person, resolution)
    return stored_channels(company_id)


def main() -> int:
    checks: list[tuple[str, bool]] = []
    from leadgen.pipeline import load_config

    cfg = load_config()

    print("[без решений]")
    fresh_db()
    rows = run_company({}, cfg)
    checks.append(("оба канала в базе", len(rows) == 2))
    checks.append(("телеграм остался догадкой", all(s == 1 for k, v, s, n in rows if k == "telegram")))

    print("\n[«не тот» доезжает до базы]")
    fresh_db()
    store.save_verdict("telegram", "@Sergey_Shulyak", "no", person_name="Шуляк")
    rows = run_company(store.get_verdicts(), cfg)
    checks.append(("телеграм удалён из базы", all(k != "telegram" for k, v, s, n in rows)))
    checks.append(("почта не тронута", any(k == "email" for k, v, s, n in rows)))
    checks.append(("причина названа в карточке", "снято вручную" in last_reasons()))

    print("\n[«тот» доезжает до базы]")
    fresh_db()
    store.save_verdict("telegram", "@Sergey_Shulyak", "yes", person_name="Шуляк")
    rows = run_company(store.get_verdicts(), cfg)
    tg = [r for r in rows if r[0] == "telegram"]
    checks.append(("телеграм на месте", len(tg) == 1))
    checks.append(("сила 2", tg and tg[0][2] == 2))
    checks.append(("в примечании отметка", tg and tg[0][3].startswith("подтверждено вручную")))

    print("\n[решение переживает перезапись]")
    fresh_db()
    store.save_verdict("telegram", "@Sergey_Shulyak", "yes")
    store.save_verdict("telegram", "sergey_shulyak", "no")
    rows = store.get_verdicts()
    checks.append(("одна строка, а не две", len(rows) == 1))
    checks.append(("побеждает последнее решение", list(rows.values())[0] == "no"))

    print("\n[неизвестное решение не пишется]")
    fresh_db()
    try:
        store.save_verdict("telegram", "@x", "может быть")
        checks.append(("ValueError поднят", False))
    except ValueError:
        checks.append(("ValueError поднят", True))
    checks.append(("база пуста", store.get_verdicts() == {}))

    print("\n[счётчики в статистике]")
    fresh_db()
    store.save_verdict("telegram", "@a", "yes")
    store.save_verdict("telegram", "@b", "no")
    store.save_verdict("email", "c@d.ru", "no")
    stats = store.stats(make_run())
    checks.append(("один «тот»", stats["marked_yes"] == 1))
    checks.append(("два «не тот»", stats["marked_no"] == 2))

    print("\n[ключ из базы совпадает с ключом из кода]")
    fresh_db()
    store.save_verdict("Telegram", "@Sergey_Shulyak", "yes")
    db_key = next(iter(store.get_verdicts()))
    checks.append(("ключи равны", db_key == key("telegram", "@sergey_shulyak")))

    print("\n[точность по источникам]")
    fresh_db()
    run_company({}, cfg, channels=[
        Channel("telegram", "@a", "userbot", "https://t.me/a", strength=1),
        Channel("telegram", "@b", "userbot", "https://t.me/b", strength=1),
        Channel("telegram", "@c", "phone", "https://t.me/+7", strength=2),
    ])
    store.save_verdict("telegram", "@a", "yes")
    store.save_verdict("telegram", "@b", "no")
    store.save_verdict("telegram", "@c", "yes")
    prec = {p["source"]: p for p in store.precision_by_source()}
    checks.append(("юзербот: 1 попадание из 2", prec["userbot"]["precision"] == 0.5))
    checks.append(("телефон: 1 из 1", prec["phone"]["precision"] == 1.0))
    checks.append(("счётчики по источнику", (prec["userbot"]["yes"], prec["userbot"]["no"]) == (1, 1)))
    checks.append(("лучший источник первым", store.precision_by_source()[0]["source"] == "phone"))

    print("\n[один аккаунт нашли два источника]")
    fresh_db()
    run_company({}, cfg, channels=[
        Channel("telegram", "@both", "userbot", "https://t.me/both", strength=1),
        Channel("telegram", "@both", "phone", "https://t.me/both", strength=2),
    ])
    store.save_verdict("telegram", "@both", "yes")
    prec = {p["source"]: p for p in store.precision_by_source()}
    checks.append(("засчитан юзерботу", prec["userbot"]["yes"] == 1))
    checks.append(("засчитан телефону", prec["phone"]["yes"] == 1))

    print("\n[решение по каналу, которого нет в базе]")
    fresh_db()
    store.save_verdict("telegram", "@ghost", "no")
    prec = store.precision_by_source()
    checks.append(("источник помечен как неизвестный", len(prec) == 1 and prec[0]["source"] == "?"))
    checks.append(("ошибка учтена", prec[0]["no"] == 1))

    print("\n[без отметок отчёта нет]")
    fresh_db()
    checks.append(("пустой список, а не пустая строка", store.precision_by_source() == []))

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
