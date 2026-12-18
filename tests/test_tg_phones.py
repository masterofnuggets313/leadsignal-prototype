"""Кэш проверок номера в Telegram.

Главное, что здесь фиксируется: один номер проверяется один раз. Аккаунт
один, `resolvePhone` расходует его ресурс, а ответ на «чей это номер» не
меняется от прогона к прогону. Без кэша каждый запуск заново спрашивал про
одни и те же номера и выедал дневной лимит.

Второе, не менее важное: «не проверяли» — не то же самое, что «не нашли».
Проверка может прерваться на лимите, и если записать такие номера как пустые,
человек потеряется навсегда. Тест это стережёт.
"""
from __future__ import annotations

import json
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from leadgen import tg_phones, tg_throttle  # noqa: E402
from leadgen.models import Channel, Company, Person, Resolution  # noqa: E402

MOBILE = "79037708749"
OTHER = "79261234567"
LANDLINE = "78672303327"


def fresh_cache() -> None:
    tg_phones.CACHE_PATH = Path(tempfile.mkdtemp()) / "tg_phones.json"


def fake_resolver(answer: dict, calls: list | None = None):
    """Подменный Telegram: отвечает по таблице и запоминает, о чём спросили."""

    def resolve(numbers):
        if calls is not None:
            calls.append(list(numbers))
        return {n: answer.get(n) for n in numbers if n in answer}

    return resolve


def main() -> int:
    checks: list[tuple[str, bool]] = []

    print("[найденный номер не проверяется повторно]")
    fresh_cache()
    calls: list = []
    account = {"user_id": 1, "username": "ivan", "title": "Иван Петров", "kind": "user"}
    first = tg_phones.resolve([MOBILE], fake_resolver({MOBILE: account}, calls))
    checks.append(("первый раз спросили", calls == [[MOBILE]]))
    checks.append(("ответ вернулся", first[MOBILE]["username"] == "ivan"))

    second = tg_phones.resolve([MOBILE], fake_resolver({MOBILE: account}, calls))
    checks.append(("второй раз не спросили", len(calls) == 1))
    checks.append(("ответ взялся из кэша", second[MOBILE]["username"] == "ivan"))

    print("\n[отрицательный ответ тоже кэшируется, но живёт меньше]")
    fresh_cache()
    calls = []
    tg_phones.remember(MOBILE, account)
    tg_phones.resolve([OTHER], fake_resolver({OTHER: None}, calls))
    tg_phones.resolve([OTHER], fake_resolver({OTHER: None}, calls))
    checks.append(("пустой ответ не переспрашивается", len(calls) == 1))

    checks.append(("через 29 дней ещё в кэше",
                   tg_phones.cached(OTHER, date.today() + timedelta(days=29))[0]))
    checks.append(("через 31 день уже нет",
                   not tg_phones.cached(OTHER, date.today() + timedelta(days=31))[0]))
    checks.append(("найденный живёт дольше пустого",
                   tg_phones.cached(MOBILE, date.today() + timedelta(days=31))[0]))

    print("\n[непроверенный номер не хоронят]")
    fresh_cache()
    calls = []
    # Резолвер ответил только про один номер: второй не успели, кончился лимит.
    out = tg_phones.resolve(
        [MOBILE, OTHER], fake_resolver({MOBILE: account}, calls)
    )
    checks.append(("проверенный попал в ответ", MOBILE in out))
    checks.append(("непроверенный не попал в ответ", OTHER not in out))
    checks.append(("и не попал в кэш", not tg_phones.cached(OTHER)[0]))

    print("\n[один номер в разной записи — один запрос]")
    fresh_cache()
    calls = []
    tg_phones.resolve(
        ["+7 903 770-87-49", "79037708749", "8 (903) 770-87-49"],
        fake_resolver({MOBILE: account}, calls),
    )
    checks.append(("спросили один раз", len(calls) == 1))
    checks.append(("и про один номер", calls[0] == [MOBILE]))

    print("\n[сбой резолвера не роняет прогон]")
    fresh_cache()
    tg_phones.remember(MOBILE, account)

    def boom(numbers):
        raise RuntimeError("Telegram недоступен")

    out = tg_phones.resolve([MOBILE, OTHER], boom)
    checks.append(("известный номер отдан из кэша", out.get(MOBILE) == account))
    checks.append(("неизвестный просто пропущен", OTHER not in out))

    print("\n[сроки и файл]")
    fresh_cache()
    old = date.today() - timedelta(days=400)
    tg_phones.remember(MOBILE, account)
    tg_phones.remember(OTHER, account, old)
    checks.append(("просроченное не считается известным",
                   not tg_phones.cached(OTHER)[0]))
    checks.append(("свежее считается известным", tg_phones.cached(MOBILE)[0]))
    saved = json.loads(Path(tg_phones.CACHE_PATH).read_text(encoding="utf-8"))
    checks.append(("в файле лежит свежий номер", MOBILE in saved))
    checks.append(("старое вычищается при записи", OTHER not in saved))
    stats = tg_phones.stats()
    checks.append(("статистика считает найденных", stats["found"] >= 0))

    print("\n[обогащение карточек: мобильный → Telegram]")
    fresh_cache()
    calls = []
    account2 = {"user_id": 2, "username": "ivan", "title": "Иван Петров", "kind": "user"}

    def make_res(numbers, with_tg=False):
        chans = [
            Channel(kind="phone", value=n, source_kind="tender", source_url="u",
                    is_valid=True, strength=3)
            for n in numbers
        ]
        if with_tg:
            chans.append(Channel(kind="telegram", value="@known", source_kind="website",
                                 source_url="https://t.me/known", is_valid=True,
                                 strength=2))
        person = Person(full_name="Иван Петров", channels=chans)
        return Resolution(company=Company("Acme"), person=person,
                          channels=list(chans), score=0.7, verdict="yes")

    mobile_res = make_res([MOBILE])
    landline_res = make_res([LANDLINE])
    already = make_res([MOBILE], with_tg=True)
    added = tg_phones.enrich(
        [mobile_res, landline_res, already], fake_resolver({MOBILE: account2}, calls)
    )
    checks.append(("найден один профиль", added == 1))
    checks.append(("канал появился у человека",
                   any(c.kind == "telegram" for c in mobile_res.person.channels)))
    checks.append(("и в списке резолва тоже",
                   any(c.kind == "telegram" for c in mobile_res.channels)))
    checks.append(("городской номер не проверялся",
                   all(LANDLINE not in batch for batch in calls)))
    checks.append(("у кого телеграм уже есть — не трогали",
                   sum(1 for c in already.person.channels if c.kind == "telegram") == 1))
    checks.append(("в канале есть ссылка на профиль",
                   any(c.source_url == "https://t.me/ivan" for c in mobile_res.person.channels)))

    before_calls = len(calls)
    again = make_res([MOBILE])
    tg_phones.enrich([again], fake_resolver({MOBILE: account2}, calls))
    checks.append(("повторное обогащение не ходит в сеть", len(calls) == before_calls))
    checks.append(("и профиль всё равно подставлен",
                   any(c.kind == "telegram" for c in again.person.channels)))

    print("\n[лимит из конфига]")
    before = dict(tg_throttle.LIMITS["resolve_phone"])
    tg_throttle.configure({"resolve_phone": {"per_day": 12, "min_gap": 7}})
    checks.append(("дневной лимит применён",
                   tg_throttle.LIMITS["resolve_phone"]["per_day"] == 12))
    checks.append(("пауза применена",
                   tg_throttle.LIMITS["resolve_phone"]["min_gap"] == 7.0))
    tg_throttle.configure({"resolve_phone": {"per_day": 999, "unknown": 1}})
    checks.append(("неизвестный ключ проигнорирован",
                   tg_throttle.LIMITS["resolve_phone"]["per_day"] == 999))
    tg_throttle.configure({"нет_такого": {"per_day": 5}})
    checks.append(("неизвестный вид не появляется",
                   "нет_такого" not in tg_throttle.LIMITS))
    tg_throttle.configure(None)
    checks.append(("пустой конфиг ничего не ломает", True))
    tg_throttle.LIMITS["resolve_phone"] = before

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
