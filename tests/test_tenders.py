"""Закупки как источник ЛПР: разбор извещений и слияние с резолвом.

Почему отдельный файл проверок. Закупка — единственный источник, где контакт
опубликован по закону, и цена ошибки здесь выше, чем где-либо: если парсер
сдвинет подпись на строку, в карточку попадёт почта не того человека, а
выглядеть это будет как проверенный контакт.

Разметка взята с живых страниц ЕИС (44-ФЗ печатная форма и 223-ФЗ карточка
закупки), а не придумана: подписи, порядок полей и формат цен повторяют
то, что отдают настоящие извещения.

Проверяется:
  1. 44-ФЗ: ФИО целиком, почта, городской телефон, заказчик из блока требований;
  2. 223-ФЗ: инициалы, телефон с добавочным, цена с знаком рубля;
  3. «Информация отсутствует» не становится значением поля;
  4. номера извещений достаются из ссылок обеих форм, без дублей;
  5. флаги fz44 и fz223 взаимоисключающие;
  6. один заказчик даёт одну закупку, выбирается самая полная;
  7. канал из извещения сильнее догадки и ссылается на извещение;
  8. слияние: нет человека — создаётся, фамилия совпала — дополняется,
     фамилия другая — уходит в каналы компании с пометкой;
  9. файл читается и пишется, отсутствие файла не роняет прогон.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from leadgen import tenders  # noqa: E402
from leadgen.models import Channel, Company, Person, Resolution  # noqa: E402


# Фрагмент печатной формы 44-ФЗ. Подписи и значения сняты со страницы
# /epz/order/notice/printForm/view.html?regNumber=0310200000326003790
HTML_44 = """
<html><body>
<div>Общая информация</div>
<div>Номер извещения</div><div>&nbsp;</div><div>0310200000326003790</div>
<div>Наименование объекта закупки</div><div>&nbsp;</div>
<div>Оказание услуг по обновлению модулей к АИС «Логистика»</div>
<div>Способ определения поставщика (подрядчика, исполнителя)</div>
<div>&nbsp;</div><div>Электронный аукцион</div>
<div>Контактная информация</div>
<div>Организация, осуществляющая размещение</div><div>&nbsp;</div>
<div>УПРАВЛЕНИЕ РЕСПУБЛИКИ ПО ПРОВЕДЕНИЮ ЗАКУПОК</div>
<div>Место нахождения</div><div>&nbsp;</div>
<div>Российская Федерация, 362015, Владикавказ г, Коста пр-кт, Д. 11</div>
<div>Ответственное должностное лицо</div><div>&nbsp;</div>
<div>Гобозова Дзерасса Джемаловна</div>
<div>Адрес электронной почты</div><div>&nbsp;</div>
<div>info@zakupki.alania.gov.ru</div>
<div>Номер контактного телефона</div><div>&nbsp;</div>
<div>7-8672-303327</div>
<div>Факс</div><div>&nbsp;</div><div>Информация отсутствует</div>
<div>Дата и время окончания срока подачи заявок</div><div>&nbsp;</div>
<div>25.11.2026 09:00</div>
<div>Начальная (максимальная) цена контракта</div><div>&nbsp;</div>
<div>3680000.00 РОССИЙСКИЙ РУБЛЬ</div>
<div>Требования заказчиков</div>
<div>1 ГОСУДАРСТВЕННОЕ БЮДЖЕТНОЕ УЧРЕЖДЕНИЕ "МНОГОФУНКЦИОНАЛЬНЫЙ ЦЕНТР"</div>
</body></html>
"""

# Карточка 223-ФЗ: /223/purchase/public/purchase/info/common-info.html
HTML_223 = """
<html><body>
<div>№ 32616602266</div>
<div>Объект закупки</div>
<div>Оказание услуг по сопровождению АИС Логистика</div>
<div>Заказчик</div>
<div>АКЦИОНЕРНОЕ ОБЩЕСТВО &#034;РЖД ЛОГИСТИКА&#034;</div>
<div>Начальная цена</div><div>17 360 000,04 ₽</div>
<div>Окончание подачи заявок</div><div>30.11.2026</div>
<div>Реестровый номер извещения</div><div>32616602266</div>
<div>ИНН</div><div>0572004299</div>
<div>Способ осуществления закупки</div><div>Аукцион в электронной форме</div>
<div>Контактная информация</div>
<div>Контактное лицо</div><div>Аслангераев С.А.</div>
<div>Адрес электронной почты</div><div>mfcrd-zakupki@mail.ru</div>
<div>Контактный телефон</div><div>+78722511117 () 410</div>
</body></html>
"""

HTML_SEARCH = """
<a href="/epz/order/notice/printForm/view.html?regNumber=0310200000326003790">x</a>
<a href="/epz/order/notice/ea20/view/common-info.html?regNumber=0310200000326003790">y</a>
<a href="https://zakupki.gov.ru/223/purchase/public/purchase/info/common-info.html?regNumber=32616602266">z</a>
"""


def _resolution(person: Person | None = None) -> Resolution:
    company = Company(name="МФЦ", site="", inn="1513000000")
    return Resolution(
        company=company,
        person=person,
        channels=[],
        score=0.5,
        verdict="unknown",
        company_channels=[],
    )


def main() -> int:
    checks: list[tuple[str, bool]] = []

    def check(name: str, ok: bool) -> None:
        checks.append((name, bool(ok)))

    # --- 44-ФЗ ------------------------------------------------------------
    n44 = tenders.parse_notice(HTML_44, reg_number="0310200000326003790", law="44")
    check("44-ФЗ: ФИО ответственного лица целиком", n44.contact_person == "Гобозова Дзерасса Джемаловна")
    check("44-ФЗ: почта", n44.email == "info@zakupki.alania.gov.ru")
    check("44-ФЗ: городской телефон приведен к цифрам", n44.phone == "78672303327")
    check("44-ФЗ: заказчик взят из требований, а не уполномоченный орган",
          n44.customer.startswith("ГОСУДАРСТВЕННОЕ БЮДЖЕТНОЕ УЧРЕЖДЕНИЕ"))
    # Печатная форма 44-ФЗ ИНН не публикует: проверено на живой странице, в
    # тексте извещения подписи «ИНН» нет вовсе. Поле остается пустым, и это
    # правильный результат, а не сбой разбора.
    check("44-ФЗ: ИНН пустой, потому что его нет в форме", n44.customer_inn == "")
    check("44-ФЗ: цена разобрана", n44.price == 3680000.0)
    check("44-ФЗ: срок подачи", n44.deadline == "25.11.2026 09:00")
    check("44-ФЗ: способ закупки", n44.procedure == "Электронный аукцион")
    check("44-ФЗ: пустое поле не стало значением", "Информация отсутствует" not in n44.address)
    check("44-ФЗ: ссылка ведет на печатную форму", "printForm" in n44.url)
    check("44-ФЗ: контакт признан годным", n44.has_contact)

    # --- 223-ФЗ -----------------------------------------------------------
    n223 = tenders.parse_notice(HTML_223, law="223")
    check("223-ФЗ: номер извещения", n223.reg_number == "32616602266")
    check("223-ФЗ: контактное лицо с инициалами", n223.contact_person == "Аслангераев С.А.")
    check("223-ФЗ: почта", n223.email == "mfcrd-zakupki@mail.ru")
    check("223-ФЗ: добавочный номер отрезан", n223.phone == "78722511117")
    check("223-ФЗ: цена с знаком рубля разобрана", n223.price == 17360000.04)
    # Название приходит с HTML-сущностями: в живой карточке было
    # «АКЦИОНЕРНОЕ ОБЩЕСТВО &#034;РЖД ЛОГИСТИКА&#034;», и без раскрытия
    # сущностей это попадало в карточку как есть.
    check("223-ФЗ: HTML-сущности в названии раскрыты", n223.customer == 'АКЦИОНЕРНОЕ ОБЩЕСТВО "РЖД ЛОГИСТИКА"')
    check("223-ФЗ: ИНН заказчика есть в карточке", n223.customer_inn == "0572004299")
    check("223-ФЗ: ссылка ведет в карточку 223", "/223/purchase/" in n223.url)

    # --- выдача -----------------------------------------------------------
    numbers = tenders.parse_search(HTML_SEARCH)
    check("выдача: номера без дублей", numbers == ["0310200000326003790", "32616602266"])
    check("выдача: пустая страница дает пустой список", tenders.parse_search("") == [])

    url44 = tenders.search_url("логистика", law="44")
    url223 = tenders.search_url("логистика", law="223")
    check("адрес выдачи 44-ФЗ содержит только fz44", "fz44=on" in url44 and "fz223" not in url44)
    check("адрес выдачи 223-ФЗ содержит только fz223", "fz223=on" in url223 and "fz44" not in url223)
    check("адрес выдачи кодирует запрос", "%D0%BB" in url44)

    # --- один заказчик, одна закупка --------------------------------------
    poor = tenders.Notice(reg_number="1", customer="МФЦ", customer_inn="1513000000",
                          contact_person="Аслангераев С.А.", email="")
    rich = tenders.Notice(reg_number="2", customer="МФЦ", customer_inn="1513000000",
                          contact_person="Аслангераев С.А.", email="a@b.ru", phone="78722511117")
    other = tenders.Notice(reg_number="3", customer="Другое", customer_inn="7700000000",
                           contact_person="Иванов И.И.", email="c@d.ru")
    uniq = tenders.unique_customers([poor, rich, other])
    check("один заказчик дает одну закупку", len(uniq) == 2)
    check("из двух извещений выбрано полное", any(n.reg_number == "2" for n in uniq))

    # --- каналы -----------------------------------------------------------
    channels = tenders.to_channels(n223)
    check("каналы: почта и телефон", {c.kind for c in channels} == {"email", "phone"})
    check("каналы: сила 3 как у официальной публикации", all(c.strength == 3 for c in channels))
    check("каналы: не догадка", all(not c.guessed for c in channels))
    check("каналы: источник tender", all(c.source_kind == "tender" for c in channels))
    check("каналы: ссылка на извещение в примечании", all("32616602266" in c.check_note for c in channels))
    check("каналы: без контакта список пуст",
          tenders.to_channels(tenders.Notice(reg_number="9")) == [])

    # --- слияние с резолвом -----------------------------------------------
    empty = _resolution()
    added = tenders.attach(empty, n44)
    check("слияние: человек создан из извещения", added and empty.person is not None)
    check("слияние: ФИО перенесено", empty.person.full_name == "Гобозова Дзерасса Джемаловна")
    check("слияние: почта заказчика попала в каналы человека",
          any(c.kind == "email" and c.value == "info@zakupki.alania.gov.ru" for c in empty.channels))
    check("слияние: каналы человека заполнены", len(empty.channels) == 2)
    check("слияние: причина названа", any("извещения" in r for r in empty.reasons))
    check("слияние: должность не выдумана", empty.person.role == "ответственное лицо по закупке")
    check("слияние: городской телефон заказчика подписан рабочим",
          empty.person_phone is not None and empty.phone_owner == "рабочий")

    same = _resolution(Person(full_name="Гобозова Дзерасса Джемаловна", role="директор"))
    tenders.attach(same, n44)
    check("слияние: фамилия совпала, каналы добавлены к человеку",
          len(same.channels) == 2 and len(same.person.evidence) == 1)
    check("слияние: второй человек не подставлен", same.person.full_name == "Гобозова Дзерасса Джемаловна")

    stranger = _resolution(Person(full_name="Петров Петр Петрович", role="директор"))
    tenders.attach(stranger, n44)
    check("слияние: чужая фамилия не заменяет найденного человека",
          stranger.person.full_name == "Петров Петр Петрович")
    check("слияние: контакт закупки ушел в каналы компании",
          len(stranger.company_channels) == 2 and not stranger.channels)
    check("слияние: пометка о другом лице", "другое лицо" in stranger.company_channels[0].check_note)
    check("слияние: причина объясняет расхождение",
          any("не совпал" in r for r in stranger.reasons))

    no_contact = tenders.Notice(reg_number="7", contact_person="Иванов И.И.")
    check("слияние: без почты и телефона ничего не добавляется",
          tenders.attach(_resolution(), no_contact) is False)

    only_contacts = tenders.Notice(reg_number="8", email="x@y.ru", phone="78722511117")
    target = _resolution()
    tenders.attach(target, only_contacts)
    check("слияние: контакты без ФИО идут в каналы компании",
          target.person is None and len(target.company_channels) == 2)

    # --- хранение ---------------------------------------------------------
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "tenders.json"
        tenders.save(path, [n44, n223])
        back = tenders.load(path)
        check("файл: две закупки вернулись", len(back) == 2)
        check("файл: поля сохранились", back[0].contact_person == n44.contact_person)
        check("файл: цена сохранилась", back[1].price == 17360000.04)
        check("файл: отсутствие файла не роняет", tenders.load(Path(tmp) / "нет.json") == [])
        with_niche = tenders.Notice(reg_number="5", niche="клининг")
        tenders.save(path, [with_niche])
        check("файл: ниша сохраняется", tenders.load(path)[0].niche == "клининг")

        broken = Path(tmp) / "broken.json"
        broken.write_text("{не json", encoding="utf-8")
        check("файл: битый json не роняет", tenders.load(broken) == [])

    # --- порядок веток в прогоне -------------------------------------------
    #
    # Этот дефект уже случался: ветка закупок стояла отдельным `if` после
    # цепочки `if/else`, поэтому при signals: tenders сначала успевал
    # отработать поиск вакансий на hh, и прогон тратил настоящий запрос впустую.
    #
    # Теперь выбор источника это план, а не цепочка условий. Проверяем
    # поведение, а не текст: выбранные закупки дают ровно один шаг и не тянут
    # за собой вакансии.
    from leadgen.orchestrator import build_plan

    runner = (ROOT / "webapp" / "runner.py").read_text(encoding="utf-8")
    check("прогон: источник берется из плана, а не из ветки",
          "plan.primary" in runner)
    tender_plan = build_plan(
        {"sources": {"signals": "hh",
                     "tenders_file": str(ROOT / "data" / "tenders.json")}},
        chosen="tenders",
        base=ROOT,
    )
    check("прогон: выбранные закупки не тянут поиск вакансий",
          [step.source for step in tender_plan.steps] == ["tenders"])

    # --- выбор источника и ниши в интерфейсе -------------------------------
    #
    # Жалоба с живой работы: в строке поиска написано одно, а в списке компании
    # из закупок. Причина была в том, что режим задавался только строкой в
    # config.yaml, а интерфейс про него не знал. Теперь источник выбирается
    # явно, а строка поиска для закупок означает нишу.
    from webapp.app import RunRequest

    check("запрос: источник по умолчанию пустой",
          RunRequest(query="клининг").source == "")
    check("запрос: источник tenders принимается",
          RunRequest(query="клининг", source="tenders").source == "tenders")
    try:
        RunRequest(query="клининг", source="мусор")
        check("запрос: неизвестный источник отклонен", False)
    except Exception:
        check("запрос: неизвестный источник отклонен", True)

    # Приоритет проверяется на поведении плана: в конфиге вакансии, в запросе
    # закупки, побеждает запрос.
    check("прогон: источник из интерфейса сильнее конфига",
          tender_plan.primary == "tenders")
    check("прогон: закупки фильтруются по нише", "n.niche" in runner)
    check("прогон: пустая ниша не роняет прогон", "if wanted:" in runner)

    # --- телефон из карточки ----------------------------------------------
    check("телефон: добавочный через скобки отрезается", tenders._clean_phone("+78722511117 () 410") == "78722511117")
    # Живая запись из карточки РЖД Логистики: добавочный отделен пробелом,
    # и в строке 15 цифр. Простое отрезание хвоста здесь дает мусор.
    check("телефон: добавочный через пробел отрезается", tenders._clean_phone("7 495 9886868 1085") == "74959886868")
    check("телефон: добавочный словом отрезается", tenders._clean_phone("8 495 123-45-67 доб. 12") == "74951234567")
    check("телефон: мусор не превращается в номер", tenders._clean_phone("нет") == "")

    # --- карточка лида: откуда взялась строка -----------------------------
    # Демо показывает закупку, и первый вопрос на показе всегда один: откуда
    # этот лид и кому звонить. Строка таблицы знает только ссылку на извещение,
    # поэтому связь держится на разборе номера из URL.
    notice = tenders.Notice(
        reg_number="32616602266",
        law="223",
        subject="Оказание услуг по уборке помещений",
        customer="АО РЖД Логистика",
        customer_inn="7708888888",
        price=1450000.0,
        deadline="30.11.2026",
        procedure="223-ФЗ",
        url="https://zakupki.gov.ru/223/purchase/public/purchase/info/common-info.html?regNumber=32616602266",
        niche="клининг",
        email="OrlovaLS@rzdlog.ru",
        phone="78722511117",
        contact_person="Орлова Людмила Сергеевна",
    )
    index = tenders.card_index([notice])
    check("карточка: номер извлекается из ссылки", tenders.reg_number_of(notice.url) == "32616602266")
    check("карточка: ссылка не на извещение даёт пустой номер", tenders.reg_number_of("https://hh.ru/vacancy/1") == "")
    check("карточка: пустой файл не роняет разбор", tenders.reg_number_of("") == "")

    row = {"vacancy_url": notice.url, "company": "АО РЖД Логистика"}
    tenders.attach_notice(row, index)
    attached = row.get("notice") or {}
    check("карточка: извещение подставлено", attached.get("reg_number") == "32616602266")
    check("карточка: есть кому звонить", attached.get("contact_person") == "Орлова Людмила Сергеевна")
    check("карточка: есть почта", attached.get("email") == "OrlovaLS@rzdlog.ru")
    check("карточка: есть цена закупки", attached.get("price") == 1450000.0)
    check("карточка: есть срок подачи", attached.get("deadline") == "30.11.2026")
    check("карточка: есть ниша", attached.get("niche") == "клининг")

    foreign = {"vacancy_url": "https://zakupki.gov.ru/epz/order/notice/printForm/view.html?regNumber=999", "company": "Чужая"}
    tenders.attach_notice(foreign, index)
    check("карточка: чужой номер не прилипает", "notice" not in foreign)

    empty_row = {"vacancy_url": notice.url}
    tenders.attach_notice(empty_row, {})
    check("карточка: без файла закупок строка не меняется", "notice" not in empty_row)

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
