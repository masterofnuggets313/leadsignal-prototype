"""Пайплайн end-to-end: компания на входе, Resolution на выходе."""
from __future__ import annotations

import csv
import logging
import os
from pathlib import Path

import yaml

from .models import Channel, Company, Evidence, Person, Resolution
from .normalize import infer_email_pattern
from .resolve import build_resolution, merge_people
from .sources import EgrulSource, WebsiteSource, domain_for, email_candidates, fetch
from . import companium, providers, social, tg_phones, tg_throttle
from .telegram import check_handle
from .verify import SOCIAL_KINDS, check_email, check_social, verify_person_channels

log = logging.getLogger(__name__)

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "config.yaml"


def load_config(path: str | Path | None = None) -> dict:
    config_path = Path(path) if path else DEFAULT_CONFIG
    with config_path.open(encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def load_companies(path: str | Path) -> list[Company]:
    companies: list[Company] = []
    with open(path, encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            name = (row.get("name") or "").strip()
            if not name:
                continue
            companies.append(
                Company(
                    name=name,
                    site=(row.get("site") or "").strip(),
                    inn=(row.get("inn") or "").strip(),
                    segment=(row.get("segment") or "").strip(),
                )
            )
    return companies


def _company_social_is_noise(info: dict | None) -> bool:
    """Прочитанный профиль, который компанию не упоминает, — не канал компании.

    Порог по длине текста обязателен: короткая заглушка ничего не доказывает,
    и выбрасывать по ней ссылку нельзя — её опубликовала сама компания.
    """
    if not info or info.get("status") != 200:
        return False
    if not info.get("reliable"):
        return False
    return not info.get("company_match") and info.get("kind") != "group"


class Pipeline:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.website = WebsiteSource()
        self.egrul = EgrulSource(cfg["sources"].get("egrul", "fixture"))
        # Профили, которые уже отданы человеку: в каналы компании их не дублируем.
        self.personal_profiles: set[tuple[str, str]] = set()
        # Результаты чтения профилей: переиспользуются в каналах компании.
        self.profile_checks: dict[tuple[str, str], dict] = {}
        # Почему поиск не сработал — чтобы «нет контактов» не путалось с «не искали».
        self.search_note = ""
        # Почему не искались личные контакты. Отдельная строка, потому что
        # «нет телефона у ЛПР» и «провайдер не подключён» — разные факты.
        self.contacts_note = ""
        # Почему не искали в Telegram: лимит аккаунта или отсутствие сессии.
        self.telegram_note = ""
        # Почему не искали во ВКонтакте: нет ключа доступа или ошибка API.
        self.vk_note = ""
        # Найден ли сайт поиском (у компании из реестра ФНС его нет в карточке).
        self.site_note = ""

        # Адрес userbot'а на машине, где виден Telegram. hh.ru с зарубежного
        # IP отдаёт 451, Telegram с российского недоступен — поэтому половины
        # пайплайна живут в разных местах и соединяются этой командой.
        remote = (cfg.get("sources") or {}).get("userbot_remote") or ""
        if remote and not os.environ.get("TELEGRAM_REMOTE_CMD"):
            os.environ["TELEGRAM_REMOTE_CMD"] = str(remote)

        # Темп обращений к Telegram — из конфига, а не из модуля. Аккаунт один
        # и запасного нет, поэтому «не бомбить» должно быть настройкой.
        tg_throttle.configure((cfg.get("telegram") or {}).get("limits"))

    def _find_site(self, company: Company) -> None:
        """Найти сайт компании поиском: ИНН + название, порог сходства 0.51."""
        try:
            from . import sitesearch  # noqa: PLC0415 — цикл импортов

            found = sitesearch.find_site(company.name, company.inn or "")
        except Exception as exc:  # noqa: BLE001 — поиск не должен ронять прогон
            log.warning("поиск сайта для %s не сработал: %s", company.name[:40], exc)
            return
        if not found:
            return
        company.site = found["site"]
        self.site_note = f"сайт найден поиском, сходство {found['score']:.0%}"
        log.info("%s: сайт найден — %s (%s)", company.name[:40], found["site"], found["score"])

    def process(self, company: Company) -> Resolution:
        people = []
        self.personal_profiles = set()
        self.profile_checks = {}
        self.search_note = ""
        self.contacts_note = ""
        # Почему не искали в Telegram. «Лимит исчерпан» и «никого не нашли» —
        # разные факты, и в карточке они должны выглядеть по-разному.
        self.telegram_note = ""
        self.vk_note = ""
        self.companium_note = ""
        self.site_note = ""

        # Сайт идёт первым: из подвала страницы берётся ИНН, а без него
        # ЕГРЮЛ ищет по названию и находит не то юрлицо.
        if self.cfg["sources"].get("website", True):
            # У компании из реестра ФНС сайта в карточке нет — пробуем найти
            # его поиском и проверяем сходство, прежде чем обходить.
            if not (company.site or "").strip() and self.cfg["sources"].get("site_search", True):
                self._find_site(company)
            people.extend(
                self.website.crawl(
                    company,
                    timeout=self.cfg["limits"]["http_timeout"],
                    max_pages=self.cfg["limits"]["team_pages_per_site"],
                    delay=self.cfg["limits"]["request_delay"],
                    allow_render=self.cfg["sources"].get("render", True),
                )
            )

        if self.cfg["sources"].get("egrul", "off") != "off":
            people.extend(self.egrul.lookup(company))

        people = merge_people(people)

        # Userbot — единственный способ найти личный Telegram по ФИО.
        # Без сессии шаг просто пропускается, а не имитируется.
        self._enrich_with_userbot(people, company)

        # ВКонтакте: единственный источник, который отвечает на вопрос «кто
        # работает в этой компании на такой должности». Стоит один запрос на
        # человека, поэтому ограничен решающими ролями и потолком из конфига.
        self._enrich_with_vk(people, company)

        # Соцсети со страниц сайта: читаем сам профиль и требуем, чтобы в нём
        # были и имя человека, и компания. Иначе однофамилец с тем же логином.
        self._enrich_with_profiles(people, company)
        self._enrich_with_websearch(people, company)
        # Платный провайдер личных контактов. Без него потолок покрытия —
        # общий телефон и отдел продаж: сайт не публикует личный номер ЛПР.
        self._enrich_with_contacts(people, company)

        # Сначала решающие роли: верификация каналов стоит времени.
        people.sort(key=lambda p: {"decision_maker": 0, "influencer": 1}.get(p.role_class, 2))
        people = people[: self.cfg["limits"]["max_candidates_per_company"]]

        domain = domain_for(company)
        if self.cfg["sources"].get("email_patterns", True) and domain:
            pattern = self._email_pattern(domain, people)
            for person in people:
                person.channels.extend(email_candidates(person, domain, pattern))

        want_smtp = self.cfg["verify"].get("email_smtp", False)
        for person in people:
            verify_person_channels(
                person,
                want_smtp=want_smtp,
                use_dadata=bool((self.cfg.get("verify") or {}).get("email_dadata")),
            )

        # После верификации: логин проверен на существование, но не на «чей он».
        # Читаем профиль и снимаем балл, если человек в нём не назван.
        self._annotate_person_profiles(people, company)

        resolution = build_resolution(company, people, self.cfg)
        resolution.company_channels = self._company_channels(company)
        # Профиль Telegram, найденный по номеру телефона, — это конкретный
        # человек, а не компания. Если имя из профиля совпало с ФИО одного из
        # людей карточки, переносим канал к нему: продавцу важно видеть, что
        # это личный контакт ЛПР, а не «ещё одна группа компании».
        resolution.company_channels = self._attach_phone_telegram(
            resolution.company_channels, people
        )
        # Номер, который уже стоит у человека, не дублируется на компанию.
        # Один и тот же телефон с двумя источниками выглядит в карточке как
        # два разных контакта, хотя позвонить можно по одному.
        person_phones = {
            channel.value
            for person in people
            for channel in person.channels
            if channel.kind == "phone"
        }
        if person_phones:
            resolution.company_channels = [
                channel
                for channel in resolution.company_channels
                if not (channel.kind == "phone" and channel.value in person_phones)
            ]
        # Телефон проверяется последним и отдельной строкой: это не «еще один
        # канал», а условие готовности лида. Без номера карточка не продается,
        # и клиент должен увидеть это в причинах, а не догадаться по пустой
        # колонке в таблице.
        if not resolution.phone:
            resolution.reasons.append(
                "телефона нет ни у человека, ни у компании: лид не готов к звонку"
            )
        if self.website.last_note and not resolution.best_channel:
            resolution.reasons.append(self.website.last_note)
        # Отдельно и явно: «поиск не работал» — не то же самое, что «не нашлось».
        if self.search_note:
            resolution.reasons.append(self.search_note)
        if self.contacts_note:
            resolution.reasons.append(self.contacts_note)
        if self.telegram_note:
            resolution.reasons.append(self.telegram_note)
        if self.vk_note:
            resolution.reasons.append(self.vk_note)
        return resolution

    @staticmethod
    def _attach_phone_telegram(channels, people):
        """Перенести Telegram-профиль, найденный по номеру, к человеку.

        `check_note` у такого канала — «телефон, аккаунт Telegram: Ирина».
        Сверяем слова из профиля с ФИО людей карточки: если совпали хотя бы
        имя и фамилия, канал личный. Не совпало — остаётся у компании, потому
        что номер мог быть рабочим, а профиль — чьим угодно.
        """
        if not people:
            return channels
        remaining = []
        for channel in channels:
            if not (channel.kind == "telegram" and channel.source_kind == "phone"):
                remaining.append(channel)
                continue
            note = channel.check_note or ""
            title = ""
            if "аккаунт Telegram:" in note:
                title = note.split("аккаунт Telegram:", 1)[1].strip()
            elif "аккаунт есть (" in note:
                title = note.split("аккаунт есть (", 1)[1].split(")", 1)[0].strip()
            words = [w.lower().strip(".,") for w in title.split() if len(w) >= 2]
            owner = None
            if len(words) >= 2:
                for person in people:
                    own = {w.lower().strip(".,") for w in (person.full_name or "").split()}
                    if all(w in own for w in words[:2]):
                        owner = person
                        break
            if owner is None:
                remaining.append(channel)
                continue
            # Это тот же канал, что уже мог прийти из поиска по ФИО: не плодим
            # дубль по значению.
            if any(c.kind == "telegram" and c.value == channel.value for c in owner.channels):
                continue
            channel.check_note = note + "; профиль совпал с ФИО ЛПР"
            channel.strength = max(channel.strength, 3)
            owner.channels.append(channel)
        return remaining

    @staticmethod
    def _userbot_ready(module) -> tuple[bool, str]:
        """Готов ли userbot: удалённый адрес или локальная сессия.

        Удалённый режим не требует Telethon на этой машине — там работает
        отдельный процесс, и проверять локальный пакет бессмысленно. Локальный
        требует и пакет, и файл сессии, и сеть до дата-центров.
        """
        if module.remote_command():
            return True, "удалённый userbot"
        return module.available()

    def _enrich_with_contacts(self, people: list[Person], company: Company) -> None:
        """Личные контакты из платного провайдера.

        Единственный законный способ получить личный рабочий телефон ЛПР:
        сайт публикует общий номер, а не номер коммерческого директора.
        Поэтому отсутствие провайдера — это не «у человека нет телефона»,
        а «мы его не искали», и в причины это пишется отдельной строкой.

        Ошибка провайдера не должна ронять компанию: сайт уже собран, и
        терять его из-за чужого API нельзя.
        """
        mode = (self.cfg.get("contacts") or {}).get("provider", "off")
        provider = providers.build_contact_provider(mode)
        if provider is None:
            _ready, why = providers.contacts_status(mode)
            self.contacts_note = f"личные контакты не искались: {why}"
            return

        ready, why = provider.available()
        if not ready:
            self.contacts_note = f"личные контакты не искались: {why}"
            return

        added = 0
        for person in people[:10]:
            try:
                extra = provider.find_person(company, person)
            except NotImplementedError as exc:
                # Провайдер выбран, но разбор ответа не написан. Это надо
                # сказать прямо, а не показывать пустой список контактов.
                self.contacts_note = f"провайдер {provider.name}: {exc}"
                return
            except Exception as exc:  # noqa: BLE001 — чужой API, любой сбой
                log.warning("контакты %s: %s", person.full_name, exc)
                self.contacts_note = f"провайдер {provider.name} упал: {exc}"
                continue
            if extra:
                person.channels.extend(extra)
                added += len(extra)

        if added:
            log.info("%s: провайдер %s дал %d контактов", company.name, provider.name, added)
        else:
            self.contacts_note = (
                f"провайдер {provider.name} не нашёл личных контактов"
            )

    def _enrich_with_userbot(self, people: list[Person], company: Company) -> None:
        """Найти личный Telegram по ФИО через userbot.

        Два уровня, и они не смешиваются:

        - `confirmed` — в био профиля есть компания. Это канал силы 2, можно
          писать.
        - `name_only` — совпало только ФИО. Такое нельзя выдавать за контакт:
          по «Шуляк Сергей» приходит `@Sergey_Shulyak` без био, и это с равным
          успехом директор DSM Group и тёзка из другого города. Но и молчать
          нельзя — человек открывает профиль и решает сам. Поэтому сила 1 и
          явная пометка, максимум один такой кандидат на человека.
        """
        from . import telegram_userbot

        if not self.cfg["sources"].get("userbot", True):
            return
        ready, reason = self._userbot_ready(telegram_userbot)
        if not ready:
            log.info("поиск по ФИО пропущен: %s", reason)
            return

        domain = domain_for(company)
        targets = [p for p in people if not any(c.kind == "telegram" for c in p.channels)]
        if not targets:
            return

        found_map = telegram_userbot.find_many(
            [(p.full_name, company.name, domain) for p in targets]
        )

        # Лимит проверяется на той машине, где живет аккаунт, и приходит
        # обратно отдельным ключом. Проверять его здесь бессмысленно: счетчик
        # лежит рядом с сессией Telegram, а не рядом с веб-приложением, и
        # локальная проверка читала бы чужой файл.
        throttled = found_map.get("__throttled__") or []
        if throttled:
            wait = float((throttled[0] or {}).get("wait") or 0)
            if wait > 0:
                self.telegram_note = (
                    "поиск в Telegram не выполнялся: пауза после ограничения "
                    f"еще {int(wait // 60) + 1} мин. Это не «не найдено»"
                )
            else:
                self.telegram_note = (
                    "поиск в Telegram не выполнялся: дневной лимит аккаунта "
                    "исчерпан до следующих суток. Это не «не найдено»"
                )
            log.info("userbot: %s", self.telegram_note)
            return

        for person in targets:
            candidates = found_map.get(person.full_name) or []
            if not candidates:
                continue

            confirmed = [c for c in candidates if c.get("level") == "confirmed"]
            guessed = [c for c in candidates if c.get("level") == "name_only"]

            for cand in confirmed:
                person.channels.append(
                    Channel(
                        kind="telegram",
                        value=cand["username"],
                        source_kind="userbot",
                        source_url=cand["url"],
                        check_note=f"найден userbot: {cand['note']}",
                        guessed=False,
                        strength=2,
                    )
                )
                person.evidence.append(
                    Evidence("userbot", cand["url"], cand.get("bio", "")[:180] or cand["note"])
                )

            if confirmed or not guessed:
                continue
            top = guessed[0]
            person.channels.append(
                Channel(
                    kind="telegram",
                    value=top["username"],
                    source_kind="userbot",
                    source_url=top["url"],
                    check_note=f"userbot: {top['note']} — открыть профиль и сверить",
                    guessed=False,
                    strength=1,
                )
            )
            person.evidence.append(
                Evidence("userbot", top["url"], top.get("bio", "")[:180] or top["note"])
            )

    def _enrich_with_vk(self, people: list[Person], company: Company) -> None:
        """Найти профиль ВКонтакте по ФИО и компании.

        Почему отдельно от `social`: там ссылка берется со страницы сайта, и это
        факт публикации. Здесь профиль ищется запросом к API по фамилии, то есть
        это гипотеза, которую надо подтвердить компанией в профиле. Разница
        принципиальная, поэтому и источник другой (`vk_api`), и правило отбора
        строже: без компании в профиле канал получает силу 1 и пометку.

        Потолок на компанию обязателен: каждый человек — это запрос с паузой
        0,34 секунды, и на двадцати пяти кандидатах шаг съедал бы десять секунд
        прогона ради однофамильцев.
        """
        if not self.cfg["sources"].get("vk_api", False):
            return

        from . import vk

        ready, reason = vk.available()
        if not ready:
            self.vk_note = f"поиск во ВКонтакте не выполнялся: {reason}"
            log.info("vk: %s", reason)
            return

        domain = domain_for(company)
        cap = int((self.cfg.get("limits") or {}).get("vk_people_per_company", 5))
        targets = [
            p for p in people
            if not any(c.kind == "vk" for c in p.channels)
            and p.role_class in ("decision_maker", "influencer")
        ][:cap]
        if not targets:
            return

        for person in targets:
            channel, note = vk.find_channel(
                person.full_name,
                company_name=company.name,
                domain=domain,
                timeout=self.cfg["limits"]["http_timeout"],
            )
            if channel is None:
                # Причина ошибки API важнее тишины: «ключ не принят» и «профиля
                # нет» — разные факты, и второй нельзя выдавать за первый.
                if "VK " in note or "VK_ACCESS_TOKEN" in note:
                    self.vk_note = f"поиск во ВКонтакте не сработал: {note}"
                continue
            person.channels.append(channel)
            person.evidence.append(
                Evidence("vk_api", channel.value, note[:180])
            )

    def _enrich_with_websearch(self, people: list[Person], company: Company) -> None:
        """Найти профили людей через веб-поиск и подтвердить их чтением.

        Поисковик — единственный способ узнать адрес профиля, когда у сети нет
        открытого поиска людей. Но выдача полна однофамильцев: по
        `"Ушаков Александр Александрович" site:vk.com` приходит музыкант.
        Поэтому каждая ссылка проходит тот же фильтр, что и найденная на сайте:
        в профиле должны быть и человек, и компания.

        Если поисковик не пускает (капча по IP), шаг пропускается с пометкой —
        а не молча, иначе «контактов нет» будет неотличимо от «не искали».
        """
        if not self.cfg["sources"].get("websearch", True):
            return

        from . import websearch

        ready, reason = websearch.available()
        if not ready:
            self.search_note = f"веб-поиск недоступен: {reason}"
            return

        domain = domain_for(company)
        # Только решающие роли и только первые: каждый кандидат — это чтение
        # профиля браузером, а прогон должен укладываться в минуты.
        for person in people[:3]:
            if any(c.kind == "telegram" or c.kind in SOCIAL_KINDS for c in person.channels):
                continue
            checked = 0
            for candidate in websearch.find_profiles(
                person.full_name, company.name, domain, max_queries=2
            ):
                if checked >= 3:
                    break
                handles: list[tuple[str, str, str]] = []
                if candidate["is_profile"]:
                    handles.append((candidate["network"], candidate["handle"], candidate["url"]))
                elif candidate["url"].startswith("http"):
                    # Страница о человеке: ссылки на его соцсети внутри.
                    page = fetch(candidate["url"], timeout=10, allow_render=False)
                    if page is not None and page.ok:
                        for network, handle in social.extract(page.text):
                            handles.append(
                                (network, handle, social.profile_url(network, handle))
                            )
                for network, handle, url in handles:
                    checked += 1
                    result = social.confirm_profile(
                        network, handle, person.full_name, company.name, domain
                    )
                    if not result["confirmed"]:
                        continue
                    person.channels.append(
                        Channel(
                            kind=network,
                            value=handle,
                            source_kind="websearch",
                            source_url=url,
                            check_note=f"найдено поиском и подтверждено: {candidate['query']}",
                            guessed=False,
                            strength=2,
                        )
                    )
                    person.evidence.append(
                        Evidence(
                            "websearch",
                            url,
                            (candidate["snippet"] or result["quote"])[:180],
                        )
                    )
                    break

    def _annotate_person_profiles(self, people: list[Person], company: Company) -> None:
        """Проверить личные соцсети по тексту профиля.

        Существование профиля ещё не значит, что он принадлежит этому человеку:
        `vk.com/ushalmusic` существует, но это музыкант из Лесозаводска.
        Профиль, который не называет человека, опускаем до единицы — ссылка
        остаётся, но перестаёт выглядеть как подтверждённый контакт.
        """
        if not self.cfg["sources"].get("profiles", True):
            return
        domain = domain_for(company)
        for person in people:
            for channel in person.channels:
                if channel.kind not in SOCIAL_KINDS:
                    continue
                status, text = social.profile_text(channel.kind, channel.value)
                if not text:
                    continue
                named = social.mentions_person(text, person.full_name)
                company_hit = social.mentions_company(text, company.name, domain)
                if named and company_hit:
                    channel.strength = 2
                    channel.is_valid = True
                    channel.check_note = "профиль прочитан: названы человек и компания"
                elif named:
                    channel.check_note = "профиль называет человека, компанию — нет"
                else:
                    channel.strength = 1
                    channel.check_note = "профиль существует, но человека не называет"

    def _enrich_with_profiles(self, people: list[Person], company: Company) -> None:
        """Подтвердить личные соцсети по содержимому профиля.

        Логин ничего не доказывает: `vk.com/ushalmusic` — это «Ушаков Александр
        Александрович», музыкант из Лесозаводска, а не директор НОРДТЕКСа.
        Поэтому профиль читается целиком, и канал выдаётся человеку только
        если в тексте есть и его имя, и компания.

        Сообщества отсеиваются отдельно: у страницы компании тоже бывает имя
        основателя в названии, но это канал компании, а не личный контакт.
        """
        if not self.cfg["sources"].get("profiles", True):
            return
        domain = domain_for(company)

        for key, item in list(self.website.company_social.items()):
            network, handle = item["network"], item["handle"]
            # Текст читается один раз на профиль, а сверяется со всеми людьми:
            # кэш по первому человеку оставил бы остальных без проверки.
            status, text = social.profile_text(network, handle)
            kind = social.profile_kind(text)
            company_hit = social.mentions_company(text, company.name, domain)
            url = social.profile_url(network, handle)

            self.profile_checks[key] = {
                "status": status,
                "kind": kind,
                "company_match": company_hit,
                "reliable": social.read_is_reliable(network, text),
                "size": len(text),
                "note": (
                    "профиль не прочитан: сеть недоступна" if not text
                    else "страница сообщества" if kind == "group"
                    else "профиль упоминает компанию" if company_hit
                    else "компания не упомянута"
                ),
            }
            if not text or kind == "group" or not company_hit:
                continue

            for person in people:
                if any(
                    c.kind == network and c.value.lower() == handle.lower()
                    for c in person.channels
                ):
                    continue
                if not social.mentions_person(text, person.full_name):
                    continue
                person.channels.append(
                    Channel(
                        kind=network,
                        value=handle,
                        source_kind="profile",
                        source_url=url,
                        check_note="профиль прочитан: названы человек и компания",
                        guessed=False,
                        strength=2,
                    )
                )
                person.evidence.append(
                    Evidence(
                        "profile",
                        url,
                        social.quote_around(
                            text, [t for t in person.full_name.split() if len(t) >= 4]
                        )[:180],
                    )
                )
                self.personal_profiles.add(key)
                break

    def _attribution_warning(self, kind: str, handle: str, company: Company) -> str:
        """Профиль не похож на компанию? Тогда это может быть партнёр.

        Почту не проверяем: у неё домен и есть компания, а логин бывает любой.
        """
        if kind == "email":
            return ""
        if social.matches_company(kind, handle, company.name, domain_for(company)):
            return ""
        return "не совпадает с названием компании — возможно, партнёр или бренд"

    def _email_pattern(self, domain: str, people: list[Person]) -> dict:
        """Шаблон адреса домена по адресам, которые компания уже опубликовала.

        Два источника: общие адреса из подвала и страницы контактов, плюс
        адреса, стоящие рядом с ФИО на странице команды. Оба опубликованы
        самой компанией, поэтому по ним можно учить шаблон, а не придумывать
        шесть вариантов на человека.
        """
        observed = [item["value"] for item in self.website.company_emails.values()]
        for person in people:
            for channel in person.channels:
                if channel.kind == "email" and channel.source_kind == "website":
                    observed.append(channel.value)
        return infer_email_pattern(domain, observed, [p.full_name for p in people])

    def companium_channels(self, company: Company, existing: list[Channel]) -> list[Channel]:
        """Телефон и почта компании из карточки по ИНН.

        Реестр ФНС даёт название и ОКВЭД, ЕГРЮЛ даёт директора, но телефона
        не публикует ни один из них. Поэтому у компании из реестра карточка
        оставалась без номера, и это выглядело как пустая выдача, хотя
        работа была сделана. Здесь добирается именно контакт.

        Дубли не создаются: если номер уже пришёл с сайта, он точнее, потому
        что увиден в первоисточнике. Запрашиваем только недостающее, чтобы не
        тратить ограниченный лимит сервиса.
        """
        self.companium_note = ""
        if not self.cfg["sources"].get("companium", True):
            return []

        has_phone = any(c.kind == "phone" for c in existing)
        has_mail = any(c.kind == "email" for c in existing)
        if has_phone and has_mail:
            return []

        inn = (company.inn or "").strip()
        if not inn:
            self.companium_note = "ИНН неизвестен, контакты по карточке не искали"
            return []

        card = companium.lookup(inn)
        if not card.has_contacts:
            self.companium_note = card.note or "контакты не опубликованы"
            return []

        found: list[Channel] = []
        if not has_phone:
            for number in card.phones[:2]:
                found.append(
                    Channel(
                        kind="phone",
                        value=number,
                        source_kind="companium",
                        source_url=card.url,
                        is_valid=True,
                        check_note=(
                            "номер опубликован компанией; взят из карточки "
                            "companium.ru, первоисточник не проверялся"
                        ),
                        guessed=False,
                        strength=2,
                    )
                )
        if not has_mail:
            for address in card.emails[:2]:
                found.append(
                    Channel(
                        kind="email",
                        value=address,
                        source_kind="companium",
                        source_url=card.url,
                        is_valid=True,
                        check_note=(
                            "адрес опубликован компанией; взят из карточки "
                            "companium.ru, первоисточник не проверялся"
                        ),
                        guessed=False,
                        strength=1,
                    )
                )
        return found

    def _company_channels(self, company: Company) -> list[Channel]:
        """Каналы компании из подвала и страницы контактов.

        Если контакт опубликовала сама компания, это факт, даже когда проверить
        его нечем (t.me недоступен). Поэтому минимум — единица, а в пояснении
        честно написано, что именно проверено.
        """
        channels: list[Channel] = []

        # Хендлы проверяем пакетом через userbot: с российской машины t.me
        # недоступен, и без этого все каналы компании остаются «не проверено».
        tg_items = list(self.website.company_tgs.values())[:2]
        resolved: dict[str, dict | None] = {}
        if tg_items:
            from . import telegram_userbot

            if self.cfg["sources"].get("userbot", True):
                resolved = telegram_userbot.resolve_many([i["handle"] for i in tg_items])

        for item in tg_items:
            level, note, _title = check_handle(item["handle"])
            info = resolved.get(item["handle"])
            if info:
                title = info.get("title") or ""
                kind = info.get("kind") or "аккаунт"
                level = 2
                note = f"существует ({kind}{': ' + title if title else ''}), проверено userbot"
            elif item["handle"] in resolved:
                # Проверяли и не нашли: ссылка на сайте битая либо хендл вытащен
                # из пути (`/kupit`). Держим как факт со страницы, но помечаем.
                level = 0
                note = "проверено userbot: такого аккаунта нет — ссылка на сайте битая"
            elif level == 0:
                level = 1
                note = "опубликован на сайте компании; существование не проверялось"
            if item["kind"] == "bot":
                note = f"бот компании; {note}"
            warning = self._attribution_warning("telegram", item["handle"], company)
            if warning:
                note = f"{warning}; {note}"
            channels.append(
                Channel(
                    kind="telegram",
                    value=item["handle"],
                    source_kind="website",
                    source_url=item["url"],
                    is_valid=level >= 1,
                    check_note=note,
                    guessed=False,
                    strength=level,
                )
            )

        # Соцсети компании: vk, github, habr и прочие со страницы.
        for key, item in list(self.website.company_social.items())[:4]:
            # Профиль, подтверждённый как личный канал человека, здесь не нужен.
            if key in self.personal_profiles:
                continue
            level, note, _title = check_social(item["network"], item["handle"])
            if level == 0:
                level = 1
                note = "опубликован на сайте компании; существование не проверялось"

            # Прочитанный профиль точнее логина: сообщество или человек,
            # упомянута ли компания. Пометку ставим по тексту, а не по нику.
            info = self.profile_checks.get(key)
            if _company_social_is_noise(info):
                # Так отсеиваются `github.com/twbs` (автор Bootstrap, попал
                # из ссылки на библиотеку) и `vk.com/js` со страницы скрипта.
                continue
            if info and info.get("status") == 200 and info.get("reliable"):
                if info["kind"] == "group":
                    note = f"сообщество компании; {note}"
                else:
                    note = f"профиль упоминает компанию; {note}"
            else:
                warning = self._attribution_warning(item["network"], item["handle"], company)
                if warning:
                    note = f"{warning}; {note}"

            channels.append(
                Channel(
                    kind=item["network"],
                    value=item["handle"],
                    source_kind="website",
                    source_url=item["url"],
                    is_valid=level >= 1,
                    check_note=note,
                    guessed=False,
                    strength=level,
                )
            )

        # Общие адреса — первыми: на `sales@` отвечают, на `noreply@` нет.
        mailboxes = sorted(
            self.website.company_emails.values(),
            key=lambda item: (not item["generic"], len(item["value"])),
        )
        for item in mailboxes[:2]:
            level, note = check_email(
                item["value"],
                want_smtp=False,
                use_dadata=bool((self.cfg.get("verify") or {}).get("email_dadata")),
            )
            prefix = "общий адрес; " if item["generic"] else ""
            channels.append(
                Channel(
                    kind="email",
                    value=item["value"],
                    source_kind="website",
                    source_url=item["url"],
                    is_valid=level >= 1,
                    check_note=f"{prefix}опубликован на сайте; {note}",
                    guessed=False,
                    strength=level,
                )
            )

        # Телефоны компании. Три уровня достоверности: номер со страницы
        # контактов или из шапки опубликован намеренно (факт), номер из любого
        # другого места сайта тоже факт публикации, но не факт, что это номер
        # для продаж.
        for phone, item in list(self.website.general_phones.items())[:2]:
            channels.append(
                Channel(
                    kind="phone",
                    value=phone,
                    source_kind="website",
                    source_url=item["url"],
                    is_valid=True,
                    check_note="номер опубликован компанией: шапка, подвал или страница контактов",
                    guessed=False,
                    strength=2,
                )
            )
        for phone, item in list(self.website.company_phones.items())[:2]:
            if phone in self.website.general_phones or phone in self.website.person_phones:
                continue
            channels.append(
                Channel(
                    kind="phone",
                    value=phone,
                    source_kind="website",
                    source_url=item["url"],
                    is_valid=True,
                    check_note="номер найден на сайте компании",
                    guessed=False,
                    strength=1,
                )
            )
        # Городские и 8-800, которые не попали ни в общие, ни в мобильные.
        # Раньше они терялись целиком: карточка компании оставалась без
        # телефона, хотя номер был на сайте в разделе реквизитов.
        for phone, item in list(self.website.all_phones.items())[:3]:
            if (
                phone in self.website.general_phones
                or phone in self.website.company_phones
                or phone in self.website.person_phones
            ):
                continue
            channels.append(
                Channel(
                    kind="phone",
                    value=phone,
                    source_kind="website",
                    source_url=item["url"],
                    is_valid=True,
                    check_note="номер найден на странице сайта",
                    guessed=False,
                    strength=1,
                )
            )

        # Мобильные с сайта → аккаунт Telegram. Номер уникален, поэтому это
        # самый точный контакт, доступный без лицензированных данных: ФИО
        # даёт однофамильцев, а номер — конкретного человека.
        #
        # Проверка готовности обязательна. Раньше здесь стоял только флаг из
        # конфига, а `resolve_phones` внутри импортирует Telethon: без
        # установленного пакета ModuleNotFoundError вылетал наружу и ронял
        # обработку компании целиком — вместе с уже собранным сайтом.
        phone_items = list(self.website.company_phones.items())[:5]
        if phone_items and self.cfg["sources"].get("userbot", True):
            from . import telegram_userbot

            ready, why = self._userbot_ready(telegram_userbot)
            resolved_phones: dict = {}
            if not ready:
                log.info("проверка номеров пропущена: %s", why)
            else:
                try:
                    # Через кэш: номер, проверенный вчера, второй раз не
                    # спрашиваем. Один аккаунт — значит каждый повторный
                    # запрос тратит ресурс, которого нет в запасе.
                    resolved_phones = tg_phones.resolve(
                        [num for num, _ in phone_items],
                        resolver=telegram_userbot.resolve_phones,
                    )
                except Exception as exc:  # noqa: BLE001 — каналы важнее телефонов
                    log.warning("проверка номеров не удалась: %s", exc)
            for number, info in resolved_phones.items():
                if not info:
                    continue
                # Тот же конструктор, что и в закупках: один контакт не должен
                # выглядеть по-разному в зависимости от источника.
                channels.append(tg_phones.telegram_channel(number, info))

        # Телефон и почта из карточки компании по ИНН. Реестр ФНС и ЕГРЮЛ
        # телефона не публикуют вовсе, поэтому без этого шага карточка
        # остаётся без главного контакта, и заказчик справедливо считает
        # выдачу пустой: звонить некуда.
        channels.extend(self.companium_channels(company, channels))

        # Один и тот же аккаунт мог прийти и из подвала, и из телефона.
        # Ключ — вид и значение: `t.me/acme` и `vk.com/acme` это два разных
        # канала, и раньше второй молча исчезал, потому что совпадало значение.
        seen_values: set[tuple[str, str]] = set()
        unique_channels: list[Channel] = []
        for channel in channels:
            key = (channel.kind, channel.value.lower())
            if key in seen_values:
                continue
            seen_values.add(key)
            unique_channels.append(channel)

        return unique_channels

    def run(self, companies: list[Company]) -> list[Resolution]:
        results: list[Resolution] = []
        total = len(companies)
        for index, company in enumerate(companies, start=1):
            log.info("[%d/%d] %s", index, total, company.name)
            try:
                results.append(self.process(company))
            except Exception as exc:  # noqa: BLE001 — один сбой не должен ронять прогон
                log.exception("сбой на %s", company.name)
                results.append(
                    Resolution(
                        company=company,
                        person=None,
                        channels=[],
                        score=0.0,
                        verdict="no",
                        reasons=[f"ошибка пайплайна: {exc}"],
                        sources_agree=0,
                    )
                )
        return results


def write_csv(resolutions: list[Resolution], path: str | Path) -> None:
    rows = [r.as_row() for r in resolutions]
    if not rows:
        return
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
