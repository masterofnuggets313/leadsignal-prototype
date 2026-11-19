"""Проверки точки расширения источников юрлиц.

Смысл не в том, чтобы протестировать DaData (он тестируется отдельно), а в том,
чтобы зафиксировать: новый API подключается **без правки** пайплайна и
`EgrulSource`. Здесь это делается по-настоящему — подставляется свой источник,
и проверяется, что человек, доказательство и примечания приходят из него.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from leadgen.dadata import Party  # noqa: E402
from leadgen.models import Company  # noqa: E402
from leadgen.providers import DadataProvider, KonturProvider, build_provider  # noqa: E402
from leadgen.sources import EgrulSource  # noqa: E402


def make_party(inn: str = "7707083893", director: str = "Греф Герман Олегович") -> Party:
    return Party(
        inn=inn,
        name="ПАО СБЕРБАНК",
        short_name="Сбербанк",
        status="ACTIVE",
        director_name=director,
        director_post="Президент, Председатель Правления",
        confirmed_by_inn=True,
    )


class FakeProvider:
    """Новый источник: ровно три метода, ни строчки в пайплайне."""

    name = "fake"

    def __init__(self, party: Party | None = None, candidates: list[Party] | None = None,
                 ready: bool = True):
        self.party = party
        self.candidates = candidates or []
        self.ready = ready
        self.asked_inn: list[str] = []
        self.asked_names: list[str] = []

    def available(self) -> bool:
        return self.ready

    def by_inn(self, inn: str) -> Party | None:
        self.asked_inn.append(inn)
        return self.party

    def suggest(self, query: str, city: str = "", count: int = 5) -> list[Party]:
        self.asked_names.append(query)
        return self.candidates

    def source_url(self, party: Party) -> str:
        return f"https://fake.example/{party.inn}"


def main() -> int:
    checks: list[tuple[str, bool]] = []

    print("[выбор источника по конфигу]")
    checks.append(("dadata", build_provider("dadata").name == "dadata"))
    checks.append(("kontur", build_provider("kontur").name == "kontur"))
    checks.append(("fixture — не провайдер", build_provider("fixture") is None))
    checks.append(("off — не провайдер", build_provider("off") is None))
    checks.append(("опечатка не роняет", build_provider("dadta") is None))
    checks.append(("live остался совместимым", build_provider("live") is None))
    checks.append(("регистр не важен", build_provider("DaDaTa").name == "dadata"))
    checks.append(("dadata видит ключи или нет — не падает", isinstance(DadataProvider().available(), bool)))

    print("\n[контур без ключа честно молчит]")
    import os
    saved = os.environ.pop("KONTUR_API_KEY", None)
    try:
        kontur = KonturProvider()
        checks.append(("без ключа недоступен", kontur.available() is False))
        checks.append(("by_inn возвращает None, а не падает", kontur.by_inn("7707083893") is None))
        checks.append(("suggest отдаёт пустой список", kontur.suggest("Сбербанк") == []))
        checks.append(("ссылка на карточку строится", "focus.kontur.ru" in kontur.source_url(make_party())))
    finally:
        if saved is not None:
            os.environ["KONTUR_API_KEY"] = saved

    print("\n[с ключом, но без реализации — понятная ошибка]")
    os.environ["KONTUR_API_KEY"] = "test-key"
    try:
        kontur = KonturProvider()
        checks.append(("с ключом доступен", kontur.available() is True))
        raised = False
        try:
            kontur.by_inn("7707083893")
        except NotImplementedError as exc:
            raised = "leadgen/providers.py" in str(exc)
        checks.append(("ошибка указывает, где дописать", raised))
    finally:
        os.environ.pop("KONTUR_API_KEY", None)

    print("\n[источник не ломает прогон]")
    egrul = EgrulSource("kontur", provider=KonturProvider())
    people = egrul.lookup(Company(name="Сбербанк"))
    checks.append(("людей нет", people == []))
    checks.append(("причина в карточке", "не настроен" in egrul.last_note))

    os.environ["KONTUR_API_KEY"] = "test-key"
    try:
        egrul = EgrulSource("kontur", provider=KonturProvider())
        people = egrul.lookup(Company(name="Сбербанк"))
        checks.append(("недописанный источник не роняет", people == []))
        checks.append(("причина названа", "providers.py" in egrul.last_note))
    finally:
        os.environ.pop("KONTUR_API_KEY", None)

    print("\n[свой источник подключается без правок]")
    provider = FakeProvider(party=make_party())
    egrul = EgrulSource("fake", provider=provider)
    people = egrul.lookup(Company(name="Сбербанк", inn="7707083893"))
    checks.append(("человек найден", len(people) == 1))
    checks.append(("ФИО из источника", people and people[0].full_name == "Греф Герман Олегович"))
    checks.append(("роль решающая", people and people[0].role_class == "decision_maker"))
    checks.append(("доказательство из источника",
                   people and people[0].evidence[0].url == "https://fake.example/7707083893"))
    checks.append(("поиск шёл по ИНН", provider.asked_inn == ["7707083893"]))
    checks.append(("по названию не искали", provider.asked_names == []))

    print("\n[путь «по названию» помечается как неподтверждённый]")
    loose = make_party()
    loose.confirmed_by_inn = False
    provider = FakeProvider(candidates=[loose])
    egrul = EgrulSource("fake", provider=provider)
    people = egrul.lookup(Company(name="Сбербанк"))
    checks.append(("человек найден по названию", len(people) == 1))
    checks.append(("примечание про название", "по названию" in egrul.last_note))
    checks.append(("в цитате оговорка", people and "по названию" in people[0].evidence[0].quote))

    print("\n[несколько кандидатов — отказ, а не догадка]")
    provider = FakeProvider(candidates=[make_party(inn="1"), make_party(inn="2")])
    egrul = EgrulSource("fake", provider=provider)
    people = egrul.lookup(Company(name="Сбербанк"))
    checks.append(("человека нет", people == []))
    checks.append(("причина: несколько кандидатов", "2 кандидатов" in egrul.last_note))

    print("\n[пустой ответ источника]")
    provider = FakeProvider()
    egrul = EgrulSource("fake", provider=provider)
    people = egrul.lookup(Company(name="Неизвестная"))
    checks.append(("людей нет", people == []))
    checks.append(("причина: юрлицо не найдено", egrul.last_note == "юрлицо не найдено"))

    print("\n[недоступный источник]")
    provider = FakeProvider(party=make_party(), ready=False)
    egrul = EgrulSource("fake", provider=provider)
    checks.append(("не опрашивается", egrul.lookup(Company(name="X")) == []))
    checks.append(("причина: не настроен", "не настроен" in egrul.last_note))
    checks.append(("в источник не ходили", provider.asked_inn == []))

    print("\n[фикстуры остаются запасным путём]")
    egrul = EgrulSource("fixture")
    checks.append(("провайдера нет", egrul.provider is None))
    checks.append(("off отключает всё", EgrulSource("off").lookup(Company(name="X")) == []))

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
