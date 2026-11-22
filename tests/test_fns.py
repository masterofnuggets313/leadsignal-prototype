"""Проверки Прозрачного бизнеса ФНС: разбор ответа, фильтры, пагинация.

Смысл. Этот сервис закрывает главный разрыв: он умеет искать по субъекту и по
ОКВЭД и листать страницы, чего реестр МСП не умеет. Если разбор ответа сдвинется
на поле, в базу пойдет чужой ИНН или чужой регион, и карточка будет выглядеть
достоверной, оставаясь ложной. Записи в фикстуре повторяют настоящий ответ
pb.nalog.ru от 22.11.2026.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from leadgen import fns  # noqa: E402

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
        raise AssertionError(f"{label}: пусто")
    ok(label)


def falsy(value, label: str) -> None:
    if value:
        raise AssertionError(f"{label}: ожидалось пусто, получено {value!r}")
    ok(label)


# Записи сняты с ответа pb.nalog.ru/search-proc.json 22.11.2026,
# ОКВЭД 81.21, Свердловская область.
ROWS = [
    {
        "inn": "6658582856",
        "ogrn": "1269600002165",
        "namep": 'ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "ПИК КЛИНИНГ"',
        "regionname": "СВЕРДЛОВСКАЯ ОБЛ.",
        "okved2": "81.21",
        "okved2main": "81.21",
        "okved2mainname": "Деятельность по общей уборке зданий",
        "sulst_name_ex": "Действующая организация",
        "dtreg": "27.01.2026",
    },
    {
        "inn": "6684041941",
        "ogrn": "1226600025398",
        "namep": 'ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "АИКС"',
        "namec": 'ООО "АИКС"',
        "regionname": "СВЕРДЛОВСКАЯ ОБЛ",
        "okved2main": "81.21",
        "okved2mainname": "Деятельность по общей уборке зданий",
        "sulst_name_ex": "Действующая организация",
        "dtreg": "05.05.2022",
    },
    {
        "inn": "",
        "namep": "БЕЗ ИНН",
        "regionname": "СВЕРДЛОВСКАЯ ОБЛ.",
    },
    "мусор",
]


class FakeSession:
    """Сессия, отдающая заранее заданные ответы на два шага протокола."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.forms = []

    def get(self, *args, **kwargs):  # прогрев главной страницы
        return None

    def post(self, url, data=None, **kwargs):
        self.forms.append(dict(data or {}))
        payload = self.answers.pop(0) if self.answers else {}

        class Resp:
            status_code = 200
            text = "{}"

            def __init__(self, body):
                self._body = body

            def json(self):
                return self._body

        return Resp(payload)

    def close(self):
        return None


def main() -> int:
    # Кэш уводим во временный каталог: иначе тест читал бы живые ответы с диска
    # и проходил бы независимо от кода.
    fns.CACHE_DIR = Path(tempfile.mkdtemp(prefix="fns-cache-"))

    # --- чистка названий и регионов ---
    eq(fns.clean_region("СВЕРДЛОВСКАЯ ОБЛ."), "Свердловская область", "сокращение области раскрыто")
    eq(fns.clean_region("Г. МОСКВА"), "Москва", "город перед Москвой убран")
    eq(fns.clean_region("РЕСП. БАШКОРТОСТАН"), "Республика Башкортостан", "республика раскрыта")
    eq(fns.clean_region("ХАНТЫ-МАНСИЙСКИЙ АО - ЮГРА"),
       "Ханты-Мансийский автономный округ - Югра", "дефис и округ")
    eq(fns.clean_region(""), "", "пустой регион остается пустым")

    eq(fns.clean_name('ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "ПИК КЛИНИНГ"'),
       "ПИК КЛИНИНГ", "полная ОПФ снята")
    eq(fns.clean_name('ООО "АИКС"'), "АИКС", "аббревиатура и кавычки сняты")
    eq(fns.clean_name(""), "", "пустое название остается пустым")

    # --- разбор записей ---
    companies = fns.parse_rows(ROWS)
    eq(len(companies), 2, "запись без ИНН и мусор отброшены")
    first, second = companies
    eq(first.inn, "6658582856", "ИНН прочитан")
    eq(first.ogrn, "1269600002165", "ОГРН прочитан")
    eq(first.name, "ПИК КЛИНИНГ", "название почищено")
    eq(first.region, "Свердловская область", "регион почищен")
    eq(first.okved, "81.21", "ОКВЭД прочитан")
    eq(first.okved_name, "Деятельность по общей уборке зданий", "название ОКВЭД прочитано")
    truthy(first.is_active, "действующая организация узнана")
    eq(second.title, "АИКС", "короткое имя предпочтительнее полного")
    eq(fns.parse_rows(None), [], "пустой ответ дает пустой список")

    # --- форма запроса ---
    form = fns.build_form(region_code="66", okved="81.21", page=2, page_size=50)
    eq(form["mode"], "search-ul", "режим поиска организаций")
    eq(form["regionUl"], "66", "код субъекта в форме")
    eq(form["okvedUl"], "81.21", "ОКВЭД в форме")
    eq(form["page"], "2", "страница в форме")
    eq(form["pageSize"], "50", "размер страницы в форме")
    eq(form["queryUl"], "", "пустой запрос передан явно")
    big = fns.build_form(page_size=500)
    eq(big["pageSize"], "50", "размер страницы не больше предела сервиса")
    small = fns.build_form(page_size=0)
    eq(small["pageSize"], "50", "нулевой размер заменен на обычный")
    eq(fns.build_form(page=0)["page"], "1", "нулевая страница заменена на первую")

    # --- протокол из двух шагов ---
    session = FakeSession([
        {"id": "task-1", "captchaRequired": False},
        {"ul": {"data": ROWS, "rowCount": 183, "hasMore": True, "page": 1, "pageSize": 20}},
    ])
    result = fns.search(region_code="66", okved="81.21", page=1, page_size=20,
                        session=session, pause=0, use_cache=False)
    falsy(result.error, "ошибки нет")
    eq(len(result.companies), 2, "компании разобраны из второго ответа")
    eq(result.total, 183, "общее число компаний прочитано")
    truthy(result.has_more, "признак следующей страницы прочитан")
    eq(len(session.forms), 2, "сделано ровно два запроса")
    eq(session.forms[0]["regionUl"], "66", "первый запрос несет субъект")
    eq(session.forms[1]["method"], "get-response", "второй запрос забирает результат")
    eq(session.forms[1]["id"], "task-1", "второй запрос несет идентификатор задачи")

    # --- отказы ---
    no_key = fns.search(session=FakeSession([]), pause=0, use_cache=False)
    truthy(no_key.error, "без условий поиска ошибка")
    eq(no_key.companies, [], "без условий поиска пусто")

    captcha = fns.search(region_code="66", okved="81.21",
                         session=FakeSession([{"captchaRequired": True}]), pause=0, use_cache=False)
    eq(captcha.error, "сервис просит капчу", "капча это понятная причина, а не пустота")

    no_task = fns.search(region_code="66", okved="81.21",
                         session=FakeSession([{"captchaRequired": False}]), pause=0, use_cache=False)
    truthy(no_task.error, "без идентификатора задачи ошибка")

    broken = fns.search(region_code="66", okved="81.21",
                        session=FakeSession([{"id": "t"}, {}]), pause=0, use_cache=False)
    eq(broken.error, "в ответе нет раздела организаций", "ответ без раздела это ошибка")

    empty = fns.search(region_code="66", okved="81.21",
                       session=FakeSession([
                           {"id": "t"},
                           {"ul": {"data": [], "rowCount": 0, "hasMore": False}},
                       ]), pause=0, use_cache=False)
    falsy(empty.error, "пустая выдача не ошибка")
    eq(empty.companies, [], "пустая выдача без компаний")

    # --- сбор пула по нескольким ОКВЭД и страницам ---
    page_one = {"ul": {"data": ROWS, "rowCount": 183, "hasMore": True}}
    page_two = {"ul": {"data": [ROWS[0]], "rowCount": 183, "hasMore": False}}
    pool = fns.search_all(
        region_code="66",
        okveds=("81.21", "81.22"),
        limit=10,
        pages=3,
        session=FakeSession([
            {"id": "t1"}, page_one,
            {"id": "t2"}, page_two,
            {"id": "t3"}, {"ul": {"data": [ROWS[1]], "rowCount": 5, "hasMore": False}},
        ]),
        pause=0,
        use_cache=False,
    )
    falsy(pool.notes, "сбор без замечаний")
    eq([c.inn for c in pool.companies], ["6658582856", "6684041941"], "дубли по ИНН убраны")
    eq(pool.total, 183, "общее число взято по максимуму")

    limited = fns.search_all(
        region_code="66",
        okveds=("81.21",),
        limit=1,
        session=FakeSession([{"id": "t"}, page_one]),
        pause=0,
        use_cache=False,
    )
    eq(len(limited.companies), 1, "предел соблюден")

    no_codes = fns.search_all(
        region_code="66",
        okveds=(),
        query="клининг",
        limit=5,
        session=FakeSession([
            {"id": "t"}, {"ul": {"data": [], "rowCount": 0, "hasMore": False}},
        ]),
        pause=0,
        use_cache=False,
    )
    truthy(no_codes.notes, "пустой сбор объясняет причину")

    # --- перенос в сигнал ---
    pairs = fns.to_pairs(result)
    signal, profile = pairs[0]
    eq(signal.inn, "6658582856", "ИНН перенесен в сигнал")
    eq(signal.company, "ПИК КЛИНИНГ", "название перенесено")
    eq(signal.area, "Свердловская область", "в территорию идет субъект")
    eq(signal.strength, "registry", "источник помечен как реестр")
    eq(profile.domain, "", "домена у компании из реестра нет")
    eq(profile.industries, ["Деятельность по общей уборке зданий"], "отрасль перенесена")

    # --- кэш: сервис включает капчу по IP, удачный ответ должен пережить прогон ---
    fresh = fns.FnsResult()
    cached_session = FakeSession([
        {"id": "t1"},
        {"ul": {"data": ROWS, "rowCount": 2, "hasMore": False}},
    ])
    live = fns.search(region_code="66", okved="81.21", page=1, page_size=10,
                      session=cached_session, pause=0)
    falsy(live.from_cache, "первый ответ пришел из сети")
    again = fns.search(region_code="66", okved="81.21", page=1, page_size=10,
                       session=FakeSession([]), pause=0)
    falsy(again.error, "второй раз без сети обошелся")
    truthy(again.from_cache, "второй ответ взят из кэша")
    eq(len(again.companies), 2, "из кэша пришли те же компании")
    eq(again.total, 2, "из кэша пришло то же число")

    off = fns.search(region_code="66", okved="81.21", page=1, page_size=10,
                     session=FakeSession([
                         {"id": "t2"},
                         {"ul": {"data": [ROWS[0]], "rowCount": 1, "hasMore": False}},
                     ]), pause=0, use_cache=False)
    falsy(off.from_cache, "с выключенным кэшем ответ идет из сети")
    eq(len(off.companies), 1, "с выключенным кэшем данные свежие")

    path = fns._cache_path("66", "81.21", "", 1, 10)
    truthy(path.exists(), "файл кэша создан")
    path.write_text("{битый", encoding="utf-8")
    eq(fns.read_cache("66", "81.21", "", 1, 10), None, "битый кэш считается пустым")

    fns.write_cache("66", "81.22", "", 1, 10, {"data": ROWS, "rowCount": 2})
    eq(fns.read_cache("66", "81.22", "", 1, 10, ttl=0), None, "просроченный кэш не читается")
    truthy(fns.read_cache("66", "81.22", "", 1, 10), "свежий кэш читается")
    eq(fns._cache_path("66", "81.21", "", 1, 10).name, "66__81.21__any__1_10.json",
       "имя файла кэша собирается из условий")

    print(f"\nвсе проверки пройдены ({checks})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
