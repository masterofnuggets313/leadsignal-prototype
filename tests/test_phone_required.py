"""Телефон как условие лида, а не как еще один канал.

Смысл проверок: «нет телефона — нет продажи». Значит номер обязан быть в
карточке всегда, когда он вообще существует в открытых источниках, и обязан
быть подписан: личный он или компании. Второе не менее важно первого, потому
что общий номер, выданный за личный, отправляет продавца на ресепшен, и он
считает, что инструмент ошибся.

Проверяется четыре уровня, на которых телефон может потеряться:
  1. извлечение со страницы (шапка, микроразметка, городской формат);
  2. карточка и модель (чей номер);
  3. потенциал и выгрузка (номер в колонке, а не пусто);
  4. агент (охранник не должен отвергать верно найденный номер).
"""
from __future__ import annotations

import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "webapp"))

from bs4 import BeautifulSoup  # noqa: E402

import store  # noqa: E402
from leadgen import phones, tier  # noqa: E402
from leadgen import sources as sources_mod  # noqa: E402
from leadgen.agent import Ledger, Step, validate_findings  # noqa: E402
from leadgen.models import Channel, Company, Evidence, Person, Resolution  # noqa: E402
from leadgen.resolve import score_person  # noqa: E402
from leadgen.sources import _markup_phones, _phones_in  # noqa: E402

CFG = {
    "scoring": {
        "weights": {
            "source_agreement": 0.35,
            "role_match": 0.25,
            "channel_validity": 0.25,
            "recency": 0.15,
        },
        "min_sources_for_full_score": 2,
        "score_cap_below_min_sources": 0.5,
        "accept_threshold": 0.7,
    }
}


def phone(value: str, strength: int = 2, kind: str = "phone") -> Channel:
    return Channel(kind=kind, value=value, source_kind="website",
                   source_url="https://acme.ru/contacts", is_valid=True,
                   strength=strength, check_note="номер на сайте")


def person_with(channels: list[Channel]) -> Person:
    return Person(full_name="Иван Петров", role="директор",
                  role_class="decision_maker", channels=channels)


def fresh_db() -> None:
    store.DB_PATH = Path(tempfile.mkdtemp()) / "phone.sqlite3"
    store.init_db()


def seed(run_id: int, name: str, domain: str, channels: list[Channel],
         company_channels: list[Channel]) -> int:
    with store.connect() as conn:
        cur = conn.execute(
            "INSERT INTO companies (run_id, name, domain) VALUES (?,?,?)",
            (run_id, name, domain),
        )
        company_id = int(cur.lastrowid)
    person = person_with(channels)
    resolution = Resolution(company=None, person=person, channels=channels,
                            score=0.72, verdict="yes", sources_agree=2)
    store.add_person(company_id, person, resolution)
    for channel in company_channels:
        with store.connect() as conn:
            conn.execute(
                "INSERT INTO company_channels (company_id, kind, value, source_kind,"
                " source_url, is_valid, strength, check_note) VALUES (?,?,?,?,?,?,?,?)",
                (company_id, channel.kind, channel.value, channel.source_kind,
                 channel.source_url, 1 if channel.is_valid else 0, channel.strength,
                 channel.check_note),
            )
    return company_id


def main() -> int:
    checks: list[tuple[str, bool]] = []

    print("\n[извлечение номера со страницы]")
    city = phones.extract_any("Звоните: (495) 123-45-67, доб. 12")
    checks.append(("городской без кода страны", "74951234567" in city))
    checks.append(("8-800 распознан", phones.extract_any("8 800 555 35 35") == ["78005553535"]))
    checks.append(("ИНН за телефон не принят", phones.extract_any("ИНН 7701234567") == []))

    ld = BeautifulSoup(
        '<script type="application/ld+json">{"@type":"Organization",'
        '"telephone":"+7 (812) 987-65-43"}</script>',
        "html.parser",
    )
    checks.append(("номер из JSON-LD", _markup_phones(ld) == ["78129876543"]))

    itemprop = BeautifulSoup(
        '<meta itemprop="telephone" content="+7 903 770-87-49">', "html.parser"
    )
    checks.append(("номер из микроразметки", _markup_phones(itemprop) == ["79037708749"]))

    header = BeautifulSoup(
        '<header><a href="tel:+74951234567">+7 495 123-45-67</a></header>', "html.parser"
    )
    checks.append(("номер из шапки", _phones_in(header.find("header")) == ["74951234567"]))

    print("\n[один номер в разной записи]")
    checks.append(("плюс семь и восьмерка",
                   phones.same_number("+7 (495) 123 45 67", "8 495 123 45 67")))
    checks.append(("формат с дефисами",
                   phones.same_number("74951234567", "+7 495 123-45-67")))
    checks.append(("разные номера не равны",
                   not phones.same_number("74951234567", "74951234568")))

    print("\n[правдоподобность номера]")
    # Живой случай: из PDF с политикой конфиденциальности извлекся такой номер.
    checks.append(("мусор из PDF отвергнут", phones.normalize_any("72000000000") == ""))
    checks.append(("нулевой хвост отвергнут", phones.normalize_any("8 800 000 00 00") == ""))
    checks.append(("городской 495 принят", phones.normalize_any("(495) 123-45-67") == "74951234567"))
    checks.append(("мобильный принят", phones.normalize_any("+7 903 770-87-49") == "79037708749"))
    checks.append(("8-800 принят", phones.normalize_any("8 800 555 35 35") == "78005553535"))
    checks.append(("Минск принят", phones.normalize_any("+375 29 123-45-67") == "375291234567"))
    checks.append(("ИНН за номер не принят", phones.normalize_any("7701234567") == ""))

    class PdfResponse:
        status_code = 200
        headers = {"content-type": "application/pdf"}
        content = b"%PDF-1.4 1 0 obj 72000000000"
        text = "%PDF-1.4 72000000000"
        encoding = "utf-8"
        apparent_encoding = "utf-8"

    original = sources_mod.http_get
    sources_mod.http_get = lambda url, timeout=12: PdfResponse()
    try:
        pdf_page = sources_mod.fetch("https://acme.ru/policy.pdf", allow_render=False)
    finally:
        sources_mod.http_get = original
    checks.append(("PDF не разбирается как страница", pdf_page is None))

    print("\n[чей номер в карточке]")
    personal = Resolution(company=Company("Acme"), person=person_with([phone("79037708749")]),
                          channels=[phone("79037708749")], score=0.8, verdict="yes",
                          company_channels=[phone("74951234567")])
    checks.append(("личный важнее общего", personal.phone == "79037708749"))
    checks.append(("владелец личный", personal.phone_owner == "личный"))

    company_only = Resolution(company=Company("Acme"), person=person_with([]),
                              channels=[], score=0.5, verdict="unknown",
                              company_channels=[phone("74951234567")])
    checks.append(("без личного берется общий", company_only.phone == "74951234567"))
    checks.append(("владелец компания", company_only.phone_owner == "компании"))
    checks.append(("номер готов к звонку", company_only.phone_ready))

    nothing = Resolution(company=Company("Acme"), person=None, channels=[], score=0.0,
                         verdict="no", company_channels=[])
    checks.append(("пусто значит пусто", nothing.phone == ""))
    checks.append(("причина названа", "телефона нет" in nothing.phone_note))

    row = personal.as_row()
    checks.append(("номер попал в строку", row["phone"] == "79037708749"))
    checks.append(("владелец попал в строку", row["phone_owner"] == "личный"))

    print("\n[потенциал: телефон поднимает лид]")
    with_phone = tier.classify(
        [{"full_name": "Иван Петров", "role_class": "decision_maker",
          "channels": [{"kind": "phone", "value": "79037708749", "status": "probable",
                        "guessed": False, "strength": 2}]}],
        [],
    )
    without_phone = tier.classify(
        [{"full_name": "Иван Петров", "role_class": "decision_maker",
          "channels": [{"kind": "telegram", "value": "@ivan", "status": "probable",
                        "guessed": False, "strength": 2}]}],
        [],
    )
    checks.append(("личный номер делает горячим", with_phone["tier"] == "hot"))
    checks.append(("телефон поднимает приоритет выше мессенджера",
                   with_phone["priority"] > without_phone["priority"]))
    checks.append(("подсказка про звонок", "звонить" in with_phone["phone_hint"]))
    checks.append(("без номера лид не готов", without_phone["phone_ready"] is False))
    checks.append(("без номера подсказка честная",
                   "телефона нет" in without_phone["phone_hint"]))

    company_phone_tier = tier.classify(
        [{"full_name": "Иван Петров", "role_class": "decision_maker", "channels": []}],
        [{"kind": "phone", "value": "74951234567", "status": "verified",
          "guessed": False, "strength": 2}],
    )
    checks.append(("общий номер компании засчитан", company_phone_tier["phone_ready"]))
    checks.append(("владелец общий", company_phone_tier["phone_owner"] == "компании"))

    print("\n[выгрузка: колонка не пустая]")
    fresh_db()
    with store.connect() as conn:
        cur = conn.execute(
            "INSERT INTO runs (query, area, pages, min_strength, status, note, created_at)"
            " VALUES ('тест','msk',1,'warm','done','',?)",
            (datetime.now().isoformat(timespec="seconds"),),
        )
        run_id = int(cur.lastrowid)
    seed(run_id, "Acme", "acme.ru", [phone("74951234567", strength=1)],
         [phone("74951234567", strength=2)])
    beta_id = seed(run_id, "Beta", "beta.ru", [],
                   [phone("78129876543", strength=2)])
    rows = {row["company"]: row for row in store.export_rows()}
    checks.append(("у человека без своего номера стоит номер компании",
                   rows["Beta"]["phone"] == "78129876543"))
    checks.append(("и подписан как номер компании",
                   rows["Beta"]["phone_owner"] == "компании"))
    checks.append(("колонка владельца в выгрузке",
                   any(key == "phone_owner" for key, _ in store.EXPORT_COLUMNS)))

    # Карточка лида: именно она падала с 500, когда номер появился, а импорт
    # модуля телефонов жил только внутри другой функции.
    card = store.get_lead(beta_id)
    checks.append(("карточка отдается без ошибки", isinstance(card, dict)))
    checks.append(("номер в карточке читаемый",
                   card.get("phone_pretty") == "+7 812 987-65-43"))
    checks.append(("владелец в карточке", card.get("phone_owner") == "компании"))

    print("\n[агент: верный номер не отвергается]")
    ledger = Ledger()
    ledger.add(Step(1, "fetch", {}, True, "ok", url="https://acme.ru/contacts",
                    text="Коммерческий директор Иванов Иван Петрович. "
                         "Тел: +7 (495) 123-45-67"))
    final = {
        "verdict": "yes",
        "person": {"full_name": "Иванов Иван Петрович", "role": "коммерческий директор"},
        "channel": {"kind": "phone", "value": "8 495 123 45 67"},
        "source_url": "https://acme.ru/contacts",
        "confidence": 0.9,
        "reasoning": "на странице контактов указан директор и его номер",
    }
    checks.append(("номер в другом формате принят", validate_findings(final, ledger)[0]))

    short_name = dict(final)
    short_name["person"] = {"full_name": "Иванов Иван", "role": "директор"}
    checks.append(("фамилия и имя без отчества приняты",
                   validate_findings(short_name, ledger)[0]))

    only_patronymic = Ledger()
    only_patronymic.add(Step(1, "fetch", {}, True, "ok", url="https://acme.ru/contacts",
                             text="Петрович отвечает за продажи. Тел: +7 (495) 123-45-67"))
    checks.append(("одно отчество доказательством не считается",
                   not validate_findings(final, only_patronymic)[0]))

    print("\n[score без выдуманной свежести]")
    two_sources = person_with([phone("79037708749")])
    two_sources.evidence = [
        Evidence("website", "https://acme.ru", "команда"),
        Evidence("egrul", "https://dadata.ru", "директор"),
    ]
    score_now, _, reasons_now = score_person(two_sources, CFG)
    checks.append(("без дат свежесть не выдумывается",
                   any("свежесть" in reason for reason in reasons_now)))
    checks.append(("score остается выше порога", score_now >= 0.7))

    stale = person_with([phone("79037708749")])
    stale.evidence = list(two_sources.evidence)
    stale.channels[0].found_at = (datetime.now() - timedelta(days=400)).isoformat(timespec="seconds")
    score_stale, _, _ = score_person(stale, CFG)
    fresh = person_with([phone("79037708749")])
    fresh.evidence = list(two_sources.evidence)
    fresh.channels[0].found_at = datetime.now().isoformat(timespec="seconds")
    score_fresh, _, _ = score_person(fresh, CFG)
    checks.append(("старый канал оценивается ниже свежего", score_stale < score_fresh))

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
