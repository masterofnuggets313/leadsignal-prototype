"""Проверки исходных контактов из загруженной базы и SSRF-защиты поиска сайта.

Смысл. Раньше импорт CSV читал только name/site/inn/city/segment: выгрузка
из Контура с готовыми телефонами и почтами теряла контакты. Теперь они
сохраняются как каналы компании со статусом «исходные данные».
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "webapp"))

from leadgen import companies, sitesearch  # noqa: E402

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
    tmp = Path(tempfile.mkdtemp())

    # 1. CSV с русскими колонками и разделителем «;» — контакты читаются.
    csv_semi = tmp / "semi.csv"
    csv_semi.write_text(
        "Название;ИНН;Телефон;E-mail;Руководитель;Должность;ОГРН\n"
        "ООО Ромашка;7707083893;+7 (495) 123-45-67;info@romashka.ru, dir@romashka.ru;"
        "Иванов Иван Иванович;Генеральный директор;1027700132195\n",
        encoding="utf-8",
    )
    pairs = companies.load_list(csv_semi)
    eq(len(pairs), 1, "строка с разделителем «;» прочитана")
    signal, _profile = pairs[0]
    eq(signal.phones, ["+7 (495) 123-45-67"], "исходный телефон прочитан")
    eq(signal.emails, ["info@romashka.ru", "dir@romashka.ru"], "несколько почт разобраны")
    eq(signal.director, "Иванов Иван Иванович", "руководитель прочитан")
    eq(signal.ogrn, "1027700132195", "ОГРН прочитан")

    # 2. CSV с английскими колонками и запятой.
    csv_comma = tmp / "comma.csv"
    csv_comma.write_text(
        "name,inn,phones,emails,site\n"
        "ООО Лютик,7707083893,+74951234567;74959876543,\"a@l.ru,b@l.ru\",lutik.ru\n",
        encoding="utf-8",
    )
    pairs2 = companies.load_list(csv_comma)
    s2 = pairs2[0][0]
    eq(len(s2.phones), 2, "несколько телефонов разобраны")
    eq(len(s2.emails), 2, "несколько почт разобраны")

    # 3. Каналы компании: формат проверяется, мусор помечается.
    import runner  # noqa: E402

    class Sig:
        phones = ["+7 (495) 123-45-67", "12345"]
        emails = ["info@romashka.ru", "не-почта"]

    chans = runner._source_channels(Sig())
    eq(len(chans), 4, "созданы каналы из исходных контактов")
    by_value = {c.value: c for c in chans}
    truthy(by_value["+7 (495) 123-45-67"].is_valid, "корректный телефон прошёл формат")
    truthy(not by_value["12345"].is_valid, "битый телефон помечен невалидным")
    truthy(by_value["info@romashka.ru"].is_valid, "корректная почта прошла формат")
    truthy(not by_value["не-почта"].is_valid, "битая почта помечена невалидной")
    eq(by_value["+7 (495) 123-45-67"].source_kind, "import", "источник — импорт")

    # 4. SSRF: поиск сайта не ходит на localhost и внутренние адреса.
    eq(sitesearch._fetch_text("http://127.0.0.1:1/", timeout=2), "", "localhost отклонён")
    eq(sitesearch._fetch_text("http://169.254.169.254/latest/meta-data/", timeout=2), "", "metadata endpoint отклонён")
    eq(sitesearch._fetch_text("file:///etc/passwd", timeout=2), "", "схема file отклонена")

    print(f"\nвсе проверки пройдены ({checks})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
