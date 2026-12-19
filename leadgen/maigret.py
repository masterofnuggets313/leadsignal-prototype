"""Адаптер Maigret: профили в соцсетях по имени/ФИО.

Расширяет покрытие за пределы TG/WhatsApp/VK: Одноклассники, Instagram,
Threads и другие сайты из каталога Maigret.

Зарубежные сети (Instagram, Threads, Facebook, X) из РФ недоступны — поиск
идёт **только через немецкий сервер**, заданный в конфиге `maigret.remote_cmd`
или переменной `MAIGRET_REMOTE_CMD`. Без доступа адаптер возвращает пусто
и не делает вид, что проверил профили.

CAPTCHA и технические средства защиты не обходятся.
"""
from __future__ import annotations

import json
import logging
import os
import shlex
import subprocess

log = logging.getLogger(__name__)

SITES = (
    "ok.ru", "instagram.com", "threads.net", "vk.com", "telegram.me",
    "facebook.com", "x.com", "linkedin.com", "tiktok.com", "livejournal.com",
    "zen.yandex.ru", "habr.com", "github.com", "about.me",
)


def remote_command(cfg: dict | None = None) -> str:
    conf = (cfg or {}).get("maigret") or {}
    return conf.get("remote_cmd") or os.environ.get("MAIGRET_REMOTE_CMD", "").strip()


def available(cfg: dict | None = None) -> tuple[bool, str]:
    conf = (cfg or {}).get("maigret") or {}
    if not conf.get("enabled"):
        return False, "Maigret выключен в конфиге"
    if not remote_command(cfg):
        return False, "нет доступа к немецкому серверу (maigret.remote_cmd)"
    return True, ""


def search(full_name: str, cfg: dict | None = None, company: str = "") -> dict[str, list[str]]:
    """Имя → {сайт: [ссылки]}. Без доступного сервера — пусто."""
    ok, why = available(cfg)
    if not ok or not (full_name or "").strip():
        log.info("Maigret не запущен: %s", why or "пустое имя")
        return {}
    conf = (cfg or {}).get("maigret") or {}
    sites = list(conf.get("sites") or SITES)
    payload = json.dumps({"name": full_name, "company": company, "sites": sites},
                         ensure_ascii=False).encode("utf-8")
    try:
        proc = subprocess.run(
            shlex.split(remote_command(cfg)) + ["--search"],
            input=payload,
            capture_output=True,
            timeout=int(conf.get("timeout", 120)),
        )
        data = json.loads(proc.stdout.decode("utf-8", errors="replace") or "{}")
        if not isinstance(data, dict):
            return {}
        out: dict[str, list[str]] = {}
        for site, urls in data.items():
            name = str(site).lower()
            if not any(s.lower().split(".")[0] in name for s in sites):
                continue
            out[str(site)] = [str(u) for u in (urls or [])]
        return out
    except Exception as exc:  # noqa: BLE001 — внешний сервис
        log.warning("Maigret не ответил: %s", str(exc)[:160])
        return {}
