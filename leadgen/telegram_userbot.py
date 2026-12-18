"""Telegram через userbot (Telethon) — единственный способ точно проверить хендл
и найти личный аккаунт человека.

Почему именно userbot, а не бот. Bot API не умеет искать людей и не может
написать первым тому, кто не начинал диалог. Аккаунт пользователя умеет:
`get_entity('@x')` отвечает и «да», и «нет» по любому публичному хендлу,
`contacts.Search` ищет людей по имени, `GetFullUser` отдаёт био — а в био
люди сами пишут «директор по продажам, такая-то компания».

Честно про границы:

1. Нужны `api_id`/`api_hash` с my.telegram.org и номер телефона. Без них
   модуль не подключается — и не притворяется, что подключился.
2. Из закрытых сетей дата-центры Telegram недоступны (проверено: TCP-таймаут
   до 149.154.167.99:443). Тогда `available()` возвращает False, а пайплайн
   работает как раньше — без выдуманных контактов.
3. Поиск по имени возвращает однофамильцев. Поэтому кандидат принимается
   только если совпало имя И есть подтверждение в био/компании. Иначе —
   отклоняется. Однофамилец хуже, чем ничего.

Конфиг: `telegram.local.json` рядом с проектом или переменные окружения
TELEGRAM_API_ID / TELEGRAM_API_HASH / TELEGRAM_PHONE / TELEGRAM_SESSION.
Файл сессии в git не попадает (см. .gitignore).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shlex
import subprocess
from pathlib import Path

from . import tg_throttle
from .normalize import translit

log = logging.getLogger(__name__)

BASE = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE / "telegram.local.json"
DEFAULT_SESSION = str(BASE / "telegram_userbot")

# TCP-адреса дата-центров Telegram: нужны для честной диагностики сети.
DC_HOSTS = ("149.154.167.99", "149.154.167.51", "91.108.56.130")

# Однофамильцев отсекаем: без подтверждения в био кандидат не годится.
MIN_NAME_TOKENS = 2


def credentials() -> dict | None:
    """api_id/api_hash/phone из файла или окружения. None, если не настроено."""
    data: dict = {}
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("telegram.local.json не читается: %s", exc)
            data = {}

    api_id = os.environ.get("TELEGRAM_API_ID") or data.get("api_id")
    api_hash = os.environ.get("TELEGRAM_API_HASH") or data.get("api_hash")
    phone = os.environ.get("TELEGRAM_PHONE") or data.get("phone") or ""
    session = os.environ.get("TELEGRAM_SESSION") or data.get("session") or DEFAULT_SESSION

    try:
        api_id = int(api_id) if api_id else 0
    except (TypeError, ValueError):
        api_id = 0

    if not api_id or not api_hash:
        return None
    return {"api_id": api_id, "api_hash": str(api_hash), "phone": str(phone), "session": str(session)}


def telethon_installed() -> bool:
    try:
        import telethon  # noqa: F401
    except ImportError:
        return False
    return True


def network_reachable(timeout: float = 4.0) -> tuple[bool, str]:
    """Дотягиваемся ли до дата-центров Telegram. Без этого userbot бесполезен."""
    import socket

    for host in DC_HOSTS:
        sock = socket.socket()
        sock.settimeout(timeout)
        try:
            sock.connect((host, 443))
            return True, f"сеть до Telegram есть ({host}:443)"
        except OSError:
            continue
        finally:
            sock.close()
    return False, "дата-центры Telegram недоступны из этой сети (TCP-таймаут)"


_AVAILABLE_CACHE: dict = {}


def available(refresh: bool = False) -> tuple[bool, str]:
    """Готов ли userbot к работе. Возвращает (готов, причина отказа).

    Результат кэшируется: проверка сети делает TCP-коннект, а спрашивают её
    на каждый канал.
    """
    if not refresh and "value" in _AVAILABLE_CACHE:
        return _AVAILABLE_CACHE["value"]

    if not telethon_installed():
        result = (False, "Telethon не установлен (pip install telethon)")
    elif credentials() is None:
        result = (False, "нет api_id/api_hash (telegram.local.json или TELEGRAM_API_ID)")
    else:
        session_file = Path(credentials()["session"] + ".session")
        if not session_file.exists():
            result = (False, "нет файла сессии — выполните python telegram_login.py")
        else:
            ok, note = network_reachable()
            result = (True, "userbot готов") if ok else (False, note)

    _AVAILABLE_CACHE["value"] = result
    return result


def _client():
    """Создать клиента. Импорт ленивый: без Telethon остальное работает."""
    from telethon import TelegramClient

    creds = credentials()
    if creds is None:
        raise RuntimeError("нет api_id/api_hash")
    return TelegramClient(creds["session"], creds["api_id"], creds["api_hash"])


def _name_tokens(full_name: str) -> list[str]:
    return [translit(part).lower() for part in (full_name or "").split() if len(part) >= 3]


def name_matches(full_name: str, first: str, last: str) -> bool:
    """Совпало ли имя: нужно минимум два общих токена.

    Однофамилец не должен приклеиться: «Иван Петров» и «Пётр Петров» — разные.
    Имя из Telegram приходит кириллицей, ФИО у нас тоже, поэтому обе стороны
    переводим в латиницу — иначе сравнение всегда даёт ложь.
    """
    probe = re.sub(r"[^a-z0-9]", "", f"{translit(first or '')}{translit(last or '')}".lower())
    if not probe:
        return False
    tokens = _name_tokens(full_name)
    hits = [t for t in tokens if len(t) >= 4 and t in probe]
    if len(hits) >= MIN_NAME_TOKENS:
        return True
    # Одно длинное совпадение при коротком ФИО — тоже приемлемо.
    return len(tokens) < 2 and len(hits) == 1 and len(hits[0]) >= 6


def company_mentioned(bio: str, company_name: str, domain: str) -> bool:
    """Упомянута ли компания в био — независимое подтверждение, что человек тот."""
    text = (bio or "").lower()
    if not text:
        return False
    stem = re.sub(r"[^a-zа-я0-9]", "", (domain or "").split(".")[0].lower())
    if len(stem) >= 4 and stem in re.sub(r"[^a-zа-я0-9]", "", text):
        return True
    latin = re.sub(r"[^a-zа-я0-9]", "", translit(company_name or "").lower())
    if len(latin) >= 5 and latin in re.sub(r"[^a-zа-я0-9]", "", text):
        return True
    plain = re.sub(r"[^a-zа-я0-9]", "", (company_name or "").lower())
    return len(plain) >= 5 and plain in re.sub(r"[^a-zа-я0-9]", "", text)


async def _resolve_async(username: str) -> dict | None:
    from telethon.tl.functions.users import GetFullUserRequest

    client = _client()
    await client.connect()
    try:
        if not await client.is_user_authorized():
            return None

        allowed, wait = tg_throttle.check("resolve_handle")
        if not allowed:
            log.info("проверка хендлов приостановлена: лимит или пауза Telegram")
            return None
        if wait > 0:
            await asyncio.sleep(wait)
        tg_throttle.note("resolve_handle")

        try:
            entity = await client.get_entity(username)
        except Exception:  # noqa: BLE001 — Telethon кидает разные типы
            return None

        is_bot = bool(getattr(entity, "bot", False))
        username_value = getattr(entity, "username", "") or ""
        title = getattr(entity, "title", "") or ""
        first = getattr(entity, "first_name", "") or ""
        last = getattr(entity, "last_name", "") or ""
        bio = ""
        if not title:
            try:
                full = await client(GetFullUserRequest(entity))
                bio = getattr(full.full_user, "about", "") or ""
            except Exception:  # noqa: BLE001
                bio = ""
        return {
            "username": username_value or username.lstrip("@"),
            "title": title or f"{first} {last}".strip(),
            "kind": "bot" if is_bot else ("channel" if title else "user"),
            "bio": bio,
            "exists": True,
        }
    finally:
        await client.disconnect()


def resolve(username: str) -> dict | None:
    """Точная проверка хендла. None — не существует или не подключились."""
    ok, _note = available()
    if not ok:
        return None
    try:
        return asyncio.run(_resolve_async(username))
    except Exception as exc:  # noqa: BLE001
        log.warning("userbot resolve %s: %s", username, exc)
        return None


async def _search_async(query: str, limit: int = 20) -> list[dict]:
    from telethon.errors import FloodWaitError
    from telethon.tl.functions.contacts import SearchRequest
    from telethon.tl.functions.users import GetFullUserRequest

    client = _client()
    await client.connect()
    try:
        if not await client.is_user_authorized():
            return []

        allowed, wait = tg_throttle.check("search")
        if not allowed:
            log.info("поиск по ФИО приостановлен: лимит или пауза Telegram")
            return []
        if wait > 0:
            await asyncio.sleep(wait)
        tg_throttle.note("search")

        try:
            result = await client(SearchRequest(q=query, limit=limit))
        except FloodWaitError as exc:
            tg_throttle.note_flood(exc.seconds)
            return []
        found: list[dict] = []
        for user in getattr(result, "users", [])[:limit]:
            if getattr(user, "bot", False):
                continue
            bio = ""
            try:
                full = await client(GetFullUserRequest(user))
                bio = getattr(full.full_user, "about", "") or ""
            except Exception:  # noqa: BLE001
                bio = ""
            found.append(
                {
                    "username": getattr(user, "username", "") or "",
                    "first_name": getattr(user, "first_name", "") or "",
                    "last_name": getattr(user, "last_name", "") or "",
                    "bio": bio,
                }
            )
        return found
    finally:
        await client.disconnect()


def find_candidates(
    full_name: str, company_name: str = "", domain: str = "", limit: int = 20
) -> list[dict]:
    """Кандидаты по ФИО с честным уровнем подтверждения.

    Раньше функция отдавала только подтверждённых и молча теряла остальных.
    На живой выборке это выглядело как «в Telegram никого нет», хотя поиск
    возвращал точное совпадение ФИО — например `@Sergey_Shulyak` на запрос
    «Шуляк Сергей». Такое совпадение нельзя выдавать за готовый контакт, но и
    прятать нельзя: человек открывает профиль и за секунду видит, тот или нет.

    Уровни:
      confirmed — био упоминает компанию, можно писать;
      name_only — совпало ФИО, компания не подтверждена, нужен взгляд человека.
    """
    ok, _note = available()
    if not ok or not full_name:
        return []

    # Отчество в запрос не идёт. В Telegram его в имени не держат, и запрос
    # «Шуляк Сергей Александрович» возвращает ноль — проверено на живой
    # выдаче: «Шуляк Сергей» даёт 4 аккаунта, тот же запрос с отчеством — 0.
    parts = [p for p in (full_name or "").split() if len(p) >= 2]
    query = " ".join(parts[:2]) if len(parts) >= 2 else (parts[0] if parts else "")
    surname = parts[0] if parts else ""
    if not query:
        return []

    try:
        items = asyncio.run(_search_async(query, limit=limit))
    except Exception as exc:  # noqa: BLE001
        log.warning("userbot search %s: %s", query, exc)
        return []

    # Поиск по «Фамилия Имя» отдаёт единицы. Если совпадений нет вовсе,
    # пробуем одну фамилию: находится больше, но и шума больше — поэтому
    # только как второй заход.
    if not any(name_matches(full_name, i["first_name"], i["last_name"]) for i in items):
        if len(surname) >= 4:
            try:
                items = items + asyncio.run(_search_async(surname, limit=limit))
            except Exception as exc:  # noqa: BLE001
                log.warning("userbot search %s: %s", surname, exc)

    out: list[dict] = []
    seen: set[str] = set()
    for item in items:
        username = item["username"]
        if not username or username.lower() in seen:
            continue
        if not name_matches(full_name, item["first_name"], item["last_name"]):
            continue
        seen.add(username.lower())
        confirmed = company_mentioned(item["bio"], company_name, domain)
        out.append(
            {
                "username": username,
                "title": f"{item['first_name']} {item['last_name']}".strip(),
                "bio": item["bio"],
                "url": f"https://t.me/{username}",
                "level": "confirmed" if confirmed else "name_only",
                "note": (
                    "био упоминает компанию"
                    if confirmed
                    else "совпало ФИО, компания не подтверждена"
                ),
            }
        )

    out.sort(key=lambda c: (c["level"] != "confirmed", c["username"].lower()))
    return out


def find_person(full_name: str, company_name: str = "", domain: str = "") -> dict | None:
    """Подтверждённый личный аккаунт по ФИО или None.

    Строгая обёртка над find_candidates: возвращает только того, у кого в био
    есть компания. Нужна там, где контакт пойдёт в отправку без человека.
    """
    for cand in find_candidates(full_name, company_name, domain):
        if cand["level"] == "confirmed":
            return {
                "username": cand["username"],
                "title": cand["title"],
                "bio": cand["bio"],
                "confirmed_by": "био упоминает компанию",
            }
    return None


def remote_command() -> str:
    """Команда вызова userbot'а на другой машине. Пусто — работаем локально.

    Нужна потому, что две половины пайплайна несовместимы по географии:
    hh.ru отдаёт 451 с зарубежного IP, а дата-центры Telegram недоступны с
    российского. Сбор идёт там, где виден hh, поиск людей — там, где виден
    Telegram, и они соединяются ssh-вызовом.
    """
    return (os.environ.get("TELEGRAM_REMOTE_CMD") or "").strip()


def find_many(pairs: list[tuple[str, str, str]], timeout: int = 600) -> dict[str, list[dict]]:
    """Кандидаты сразу для списка людей: {ФИО: [кандидаты]}.

    Удалённый режим — один пакетный вызов на компанию. По одному человеку
    гонять ssh дорого: на каждого тратится отдельное соединение.
    """
    pairs = [(n, c, d) for n, c, d in pairs if (n or "").strip()]
    if not pairs:
        return {}

    cmd = remote_command()
    if not cmd:
        from . import tg_throttle

        allowed, wait = tg_throttle.check("search")
        if not allowed:
            return {"__throttled__": [{"wait": wait}]}
        return {name: find_candidates(name, comp, dom) for name, comp, dom in pairs}

    payload = json.dumps(
        [{"name": n, "company": c, "domain": d} for n, c, d in pairs], ensure_ascii=False
    )
    try:
        proc = subprocess.run(
            shlex.split(cmd),
            input=payload.encode("utf-8"),
            capture_output=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("userbot на удалённой машине недоступен: %s", exc)
        return {}

    if proc.returncode != 0:
        log.warning(
            "userbot удалённо вернул код %s: %s",
            proc.returncode,
            proc.stderr.decode("utf-8", "ignore")[:200],
        )
        return {}

    try:
        data = json.loads(proc.stdout.decode("utf-8", "ignore") or "{}")
    except json.JSONDecodeError as exc:
        log.warning("ответ удалённого userbot'а не разобрать: %s", exc)
        return {}

    if "error" in data:
        log.warning("удалённый userbot: %s", data["error"])
        return {}

    return {k: v for k, v in data.items() if isinstance(v, list)}


def resolve_many(handles: list[str], timeout: int = 180) -> dict[str, dict | None]:
    """Проверить существование хендлов пакетом.

    С российской машины `t.me` недоступен, поэтому обычная проверка канала
    возвращает «не проверено». Здесь существование подтверждает сам Telegram.
    """
    handles = [h for h in (handles or []) if h]
    if not handles:
        return {}

    cmd = remote_command()
    if not cmd:
        return {h: resolve(h) for h in handles}

    try:
        proc = subprocess.run(
            shlex.split(cmd) + ["--resolve"],
            input=json.dumps({"handles": handles}, ensure_ascii=False).encode("utf-8"),
            capture_output=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("проверка хендлов удалённо не удалась: %s", exc)
        return {}

    if proc.returncode != 0:
        log.warning(
            "проверка хендлов вернула код %s: %s",
            proc.returncode,
            proc.stderr.decode("utf-8", "ignore")[:200],
        )
        return {}

    try:
        data = json.loads(proc.stdout.decode("utf-8", "ignore") or "{}")
    except json.JSONDecodeError as exc:
        log.warning("ответ проверки хендлов не разобрать: %s", exc)
        return {}

    if "error" in data:
        log.warning("проверка хендлов: %s", data["error"])
        return {}

    return {k: v for k, v in data.items()}


async def _resolve_phones_async(numbers: list[str]) -> dict[str, dict | None]:
    """Номер → аккаунт Telegram. Ключ уникален, поэтому однофамильцев нет.

    `ResolvePhoneRequest` не добавляет человека в контакты, в отличие от
    ручного «сохранить номер и нажать». Сервер отвечает либо аккаунтом, либо
    ошибкой: аккаунта с таким номером нет либо владелец закрыл поиск по номеру.
    """
    from telethon.tl.functions.contacts import ResolvePhoneRequest

    from telethon.errors import FloodWaitError, PhoneNotOccupiedError

    client = _client()
    await client.connect()
    try:
        if not await client.is_user_authorized():
            return {}
        out: dict[str, dict | None] = {}
        for number in numbers:
            allowed, wait = tg_throttle.check("resolve_phone")
            if not allowed:
                log.info("проверка номеров приостановлена: лимит или пауза Telegram")
                break
            if wait > 0:
                await asyncio.sleep(wait)
            tg_throttle.note("resolve_phone")
            try:
                res = await client(ResolvePhoneRequest(phone=number))
                user_id = getattr(res.peer, "user_id", None)
                if not user_id:
                    out[number] = None
                    continue
                ent = await client.get_entity(res.peer)
                out[number] = {
                    "user_id": user_id,
                    "username": getattr(ent, "username", "") or "",
                    "title": (
                        f"{getattr(ent, 'first_name', '') or ''} "
                        f"{getattr(ent, 'last_name', '') or ''}"
                    ).strip(),
                    "kind": "user",
                }
            except PhoneNotOccupiedError:
                # Единственный честный «аккаунта нет». Важно не путать с
                # остальными ошибками: `PHONE_NOT_OCCUPIED` Telegram отдаёт и
                # когда аккаунт есть, но владелец закрыл поиск по номеру —
                # различить эти два случая снаружи невозможно.
                out[number] = None
            except FloodWaitError as exc:
                # Не «нет аккаунта», а «аккаунт устал». Записать такой номер
                # как пустой значило бы похоронить человека на 30 дней кэша.
                tg_throttle.note_flood(exc.seconds)
                log.warning("проверка номеров: пауза %s с", exc.seconds)
                break
            except Exception as exc:  # noqa: BLE001 — сеть, а не ответ Telegram
                # Прочие сбои тоже не ответ. Номер не попадает в результат,
                # значит не попадёт и в кэш — спросим в следующий раз.
                log.warning("проверка номера %s не удалась: %s", number, exc)
        return out
    finally:
        await client.disconnect()


def resolve_phones(numbers: list[str], timeout: int = 240) -> dict[str, dict | None]:
    """Пакетная проверка номеров: {номер: аккаунт или None}."""
    numbers = [n for n in (numbers or []) if n]
    if not numbers:
        return {}

    cmd = remote_command()
    if not cmd:
        return asyncio.run(_resolve_phones_async(numbers))

    try:
        proc = subprocess.run(
            shlex.split(cmd) + ["--resolve-phones"],
            input=json.dumps({"phones": numbers}, ensure_ascii=False).encode("utf-8"),
            capture_output=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("проверка номеров удалённо не удалась: %s", exc)
        return {}

    if proc.returncode != 0:
        log.warning(
            "проверка номеров вернула код %s: %s",
            proc.returncode,
            proc.stderr.decode("utf-8", "ignore")[:200],
        )
        return {}

    try:
        data = json.loads(proc.stdout.decode("utf-8", "ignore") or "{}")
    except json.JSONDecodeError as exc:
        log.warning("ответ проверки номеров не разобрать: %s", exc)
        return {}

    if "error" in data:
        log.warning("проверка номеров: %s", data["error"])
        return {}

    return {k: v for k, v in data.items()}
