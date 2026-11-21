"""VK API: поиск людей по компании и должности.

Почему эти проверки важны. VK — первый источник в системе, который отвечает на
вопрос «кто работает в этой компании», не зная фамилии. Цена ошибки здесь та же,
что у Telegram: однофамилец с похожим логином выглядит как найденный ЛПР, и
клиент пишет чужому человеку. Поэтому профиль признается контактом только когда
в нем названа компания, а совпадение одной фамилии дает силу 1 с пометкой.

Живых ответов VK в проверках нет: без ключа доступа их не получить. Ответы
собраны по документации метода и по составу объекта user, поэтому проверяется
разбор и правила отбора, а не поведение самого VK.

Проверяется:
  1. без ключа источник честно говорит, почему не работает;
  2. ошибки VK различаются: неверный ключ, лимит скорости, приватность;
  3. профиль разбирается: места работы, должность, город, телефон;
  4. фамилия обязательна, компания поднимает силу до 2;
  5. транслит: «Шуляк Сергей» находит профиль Sergey Shulyak;
  6. из нескольких профилей выбирается лучший;
  7. поиск по компании отбрасывает профили без нее;
  8. пауза между запросами выдерживается.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from leadgen import vk  # noqa: E402


class FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def json(self) -> dict:
        return self._payload


def _items(*profiles: dict) -> dict:
    return {"response": {"count": len(profiles), "items": list(profiles)}}


def _person(**kwargs) -> dict:
    base = {
        "id": 1,
        "first_name": "Сергей",
        "last_name": "Шуляк",
        "domain": "sergey_shulyak",
        "city": {"title": "Москва"},
        "occupation": {"type": "work", "name": "Директор по развитию"},
        "career": [{"company": "ООО Ромашка", "position": "Директор"}],
        "contacts": {"mobile_phone": "+7 999 123-45-67"},
        "verified": True,
    }
    base.update(kwargs)
    return base


def main() -> int:
    checks: list[tuple[str, bool]] = []

    def check(name: str, ok: bool) -> None:
        checks.append((name, bool(ok)))

    # --- доступ -----------------------------------------------------------
    import os

    saved = os.environ.pop("VK_ACCESS_TOKEN", None)
    ready, why = vk.available()
    check("без ключа источник не готов", ready is False)
    check("причина названа: нужен ключ пользователя", "пользователя" in why)

    try:
        vk.search_people(query="Иванов Иван")
        raised = False
    except vk.VkError:
        raised = True
    check("без ключа поиск не делает вид, что искал", raised)

    os.environ["VK_ACCESS_TOKEN"] = "test-token"
    ready, _ = vk.available()
    check("с ключом источник готов", ready is True)

    # --- разбор профиля ---------------------------------------------------
    profile = vk._profile(_person())
    check("профиль: имя собрано", profile.full_name == "Шуляк Сергей")
    check("профиль: город", profile.city == "Москва")
    check("профиль: должность из occupation", profile.position == "Директор по развитию")
    check("профиль: компания из career", profile.companies == ["ООО Ромашка"])
    check("профиль: телефон из contacts", profile.mobile == "+7 999 123-45-67")
    check("профиль: ссылка по домену", profile.url == "https://vk.com/sergey_shulyak")

    no_domain = vk._profile(_person(domain=""))
    check("профиль: без домена ссылка по id", no_domain.url == "https://vk.com/id1")

    study = vk._profile(_person(occupation={"type": "university", "name": "МГУ"}))
    check("профиль: учеба не становится должностью", study.position == "")

    empty = vk._profile({"id": 7})
    check("профиль: пустой ответ не роняет разбор", empty.full_name == "" and empty.companies == [])

    # --- отбор человека ---------------------------------------------------
    strength, note = vk.match_person(profile, "Шуляк Сергей Иванович", "Ромашка", "romashka.ru")
    check("отбор: фамилия и компания дают силу 2", strength == 2)
    check("отбор: пояснение называет компанию", "Ромашка" in note)

    stranger = vk._profile(_person(last_name="Иванов", career=[{"company": "Другая"}],
                                   occupation={"type": "work", "name": "Менеджер"}))
    strength, note = vk.match_person(stranger, "Шуляк Сергей", "Ромашка", "romashka.ru")
    check("отбор: чужая фамилия не подходит", strength == 0)
    check("отбор: причина отказа названа", "фамилия" in note)

    name_only = vk._profile(_person(career=[], occupation={"type": "work", "name": "Менеджер"}))
    strength, note = vk.match_person(name_only, "Шуляк Сергей", "Ромашка", "romashka.ru")
    check("отбор: совпало только ФИО, сила 1", strength == 1)
    check("отбор: пометка про отсутствие компании", "компания" in note)

    check("отбор: без ФИО профиль не годится", vk.match_person(profile, "")[0] == 0)

    latin = vk._profile(_person(first_name="Sergey", last_name="Shulyak"))
    strength, _ = vk.match_person(latin, "Шуляк Сергей", "Ромашка", "romashka.ru")
    check("отбор: транслит фамилии и имени узнается", strength >= 1)

    by_domain = vk._profile(_person(career=[{"company": "Romashka Digital"}]))
    strength, _ = vk.match_person(by_domain, "Шуляк Сергей", "Ромашка", "romashka.ru")
    check("отбор: компания узнается по домену в латинице", strength == 2)

    # --- канал ------------------------------------------------------------
    channel = vk.channel(profile, 2, "профиль называет компанию")
    check("канал: тип vk", channel.kind == "vk")
    check("канал: значение — ссылка на профиль", channel.value == "https://vk.com/sergey_shulyak")
    check("канал: не догадка", channel.guessed is False)
    check("канал: сила перенесена", channel.strength == 2)
    check("канал: пояснение сохранено", "компанию" in channel.check_note)

    # --- поиск и выбор лучшего --------------------------------------------
    calls: list[str] = []

    def fake_get(url, params=None, timeout=None):
        calls.append(url)
        return FakeResponse(_items(
            _person(id=1, domain="same_name_first", last_name="Шуляк",
                    career=[{"company": "Другая"}],
                    occupation={"type": "work", "name": "Менеджер"}),
            _person(id=2, domain="same_name_second", last_name="Шуляк",
                    career=[{"company": "Ромашка"}],
                    occupation={"type": "work", "name": "Директор"}),
        ))

    original_get = vk.requests.get
    original_sleep = vk.time.sleep
    vk.requests.get = fake_get
    vk.time.sleep = lambda seconds: None
    try:
        found = vk.search_people(query="Шуляк Сергей")
        check("поиск: оба профиля разобраны", len(found) == 2)

        best, note = vk.find_channel("Шуляк Сергей", "Ромашка", "romashka.ru")
        check("поиск: выбран профиль с компанией",
              best is not None and "same_name_second" in best.value)
        check("поиск: пояснение заполнено", bool(note))

        # Поиск по компании отбрасывает профили без нее.
        def fake_discover(url, params=None, timeout=None):
            return FakeResponse(_items(
                _person(id=3, career=[{"company": "Ромашка"}]),
                _person(id=4, career=[{"company": "Совсем другая"}]),
            ))

        vk.requests.get = fake_discover
        people, why_discover = vk.discover("Ромашка")
        check("поиск по компании: чужой профиль отброшен", len(people) == 1 and people[0].id == "3")
        check("поиск по компании: пояснение со счетом", "из 2" in why_discover)

        # Ошибки VK различаются по смыслу.
        vk.requests.get = lambda url, params=None, timeout=None: FakeResponse(
            {"error": {"error_code": 5, "error_msg": "User authorization failed"}}
        )
        try:
            vk.search_people(query="x")
            check("ошибка ключа распознана", False)
        except vk.VkError as exc:
            check("ошибка ключа распознана", exc.code == 5 and "ключ" in exc.reason)

        vk.requests.get = lambda url, params=None, timeout=None: FakeResponse(
            {"error": {"error_code": 6, "error_msg": "Too many requests per second"}}
        )
        try:
            vk.search_people(query="x")
            check("ошибка скорости распознана", False)
        except vk.VkError as exc:
            check("ошибка скорости распознана", exc.code == 6 and "част" in exc.reason)

        vk.requests.get = lambda url, params=None, timeout=None: FakeResponse(
            {"error": {"error_code": 15, "error_msg": "Access denied"}}
        )
        channel_none, why_access = vk.find_channel("Шуляк Сергей")
        check("приватность не выдается за «не найдено»",
              channel_none is None and "приватност" in why_access)

        # Пауза между запросами выдерживается.
        slept: list[float] = []
        vk.time.sleep = lambda seconds: slept.append(seconds)
        vk._LAST_CALL = 0.0
        vk.requests.get = lambda url, params=None, timeout=None: FakeResponse(_items())
        vk.search_people(query="a")
        vk.search_people(query="b")
        check("пауза между запросами выдержана", any(seconds > 0 for seconds in slept))
    finally:
        vk.requests.get = original_get
        vk.time.sleep = original_sleep

    # --- без ключа find_channel объясняет причину -------------------------
    os.environ.pop("VK_ACCESS_TOKEN", None)
    channel_none, why = vk.find_channel("Шуляк Сергей")
    check("без ключа канал не выдается", channel_none is None)
    check("без ключа причина в карточке", "VK_ACCESS_TOKEN" in why)

    people, why_discover = vk.discover("Ромашка")
    check("без ключа поиск по компании пуст", people == [])
    check("без ключа причина названа", "VK_ACCESS_TOKEN" in why_discover)

    if saved is not None:
        os.environ["VK_ACCESS_TOKEN"] = saved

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
