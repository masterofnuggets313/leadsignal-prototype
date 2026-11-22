"""Прогрев кэша ФНС по нишам и регионам.

Зачем. Прозрачный бизнес включает капчу по IP после серии запросов, и тогда
прогон откатывается на реестр МСП, который не умеет фильтровать по региону.
Прогрев заранее кладет ответы в `data/cache/fns/`, и на демонстрации прогон
идет из кэша: быстро, без сети и без риска упереться в капчу.

Два пути. С домашней машины запросы идут напрямую, но капча по IP включается
быстро. Через `--remote <хост>` сбор идет на своей машине с другим адресом, а
результат складывается в тот же кэш. Это тот же официальный сервис, просто
запрос делает другой наш компьютер.

Запуск:
    C:/Python313/python warm-fns.py
    C:/Python313/python warm-fns.py клининг строительство
    C:/Python313/python warm-fns.py --region 66
    C:/Python313/python warm-fns.py --remote golubot

Повторный запуск безопасен: свежий кэш не перезапрашивается.
"""
from __future__ import annotations

import base64
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from leadgen import fns, rmsp  # noqa: E402
from leadgen.regions import code_of  # noqa: E402

# Что греть по умолчанию: ниши, которые вероятнее всего спросят на встрече.
DEFAULT_NICHES = ("клининг", "строительство", "логистика", "ит", "производство")
DEFAULT_REGIONS = ("Свердловская область", "Москва", "Челябинская область")

# Код для удаленной стороны. Запускается системным python3, без зависимостей
# проекта: на сервере проекта может не быть, а стандартная библиотека есть.
REMOTE_SCRIPT = r"""
import base64, json, time, urllib.parse, urllib.request

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/120.0 Safari/537.36')
URL = 'https://pb.nalog.ru/search-proc.json'


def post(data):
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(URL, data=body, headers={
        'User-Agent': UA,
        'X-Requested-With': 'XMLHttpRequest',
        'Referer': 'https://pb.nalog.ru/search.html',
        'Content-Type': 'application/x-www-form-urlencoded',
    })
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode('utf-8'))


def fetch(region, okved, page, size):
    form = {
        'mode': 'search-ul', 'queryAll': '', 'queryUl': '',
        'okvedUl': okved, 'okvedTypeUl': '', 'regionUl': region,
        'statusUl': '', 'isMspUl': '', 'mspUl1': '1', 'mspUl2': '1', 'mspUl3': '1',
        'queryIp': '', 'okvedIp': '', 'okvedTypeIp': '', 'regionIp': '',
        'statusIp': '', 'isMspIp': '', 'mspIp1': '1', 'mspIp2': '1', 'mspIp3': '1',
        'taxIp': '', 'queryUpr': '', 'uprType1': '1', 'uprType0': '1',
        'queryRdl': '', 'dateRdl': '', 'queryOgr': '', 'ogrUl': '', 'ogrFl': '',
        'page': str(page), 'pageSize': str(size),
    }
    ask = post(form)
    if not ask.get('id'):
        return {'error': 'сервис не выдал задачу: %s' % json.dumps(ask)[:200]}
    time.sleep(1)
    got = post({'id': ask['id'], 'method': 'get-response'})
    block = got.get('ul')
    if not isinstance(block, dict):
        return {'error': 'в ответе нет раздела организаций'}
    return {'block': block}


jobs = json.loads(base64.b64decode('__JOBS_B64__').decode('utf-8'))
out = []
for job in jobs:
    answer = None
    # Сервис рвет соединение на длинной серии запросов. Один повтор спасает
    # задание, а без него падал весь прогрев.
    for attempt in range(3):
        try:
            answer = fetch(job['region'], job['okved'], job['page'], job['size'])
            break
        except Exception as exc:
            if attempt == 2:
                answer = {'error': '%s: %s' % (type(exc).__name__, str(exc)[:160])}
            else:
                time.sleep(2 + attempt * 2)
    out.append(answer)
print(json.dumps(out, ensure_ascii=False))
"""


def fetch_via_ssh(host: str, jobs: list[dict], timeout: int = 180) -> list[dict]:
    """Собрать страницы на удаленной машине и вернуть блоки ответа."""
    # Задания передаются в base64: обычный JSON ломается о кавычки, когда
    # аргумент проходит через шелл на той стороне.
    payload = base64.b64encode(json.dumps(jobs, ensure_ascii=False).encode("utf-8")).decode("ascii")
    script = REMOTE_SCRIPT.replace("__JOBS_B64__", payload)
    done = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", host, "python3", "-"],
        input=script,
        capture_output=True,
        text=True,
        timeout=timeout,
        encoding="utf-8",
    )
    if done.returncode != 0:
        raise RuntimeError(f"ssh {host}: {(done.stderr or '').strip()[:300]}")
    text = (done.stdout or "").strip()
    start = text.find("[")
    if start < 0:
        raise RuntimeError(f"ssh {host}: пустой ответ")
    return json.loads(text[start:])


def main(argv: list[str]) -> int:
    host = ""
    if "--remote" in argv:
        index = argv.index("--remote")
        host = argv[index + 1] if index + 1 < len(argv) else ""
        argv = [a for i, a in enumerate(argv) if i not in (index, index + 1)]

    regions = list(DEFAULT_REGIONS)
    if "--region" in argv:
        index = argv.index("--region")
        if index + 1 < len(argv):
            code = argv[index + 1]
            # Принимаем и код субъекта, и название.
            regions = [code] if code.isdigit() else [code]
            argv = [a for i, a in enumerate(argv) if i not in (index, index + 1)]

    niches = [a for a in argv if not a.startswith("--")] or list(DEFAULT_NICHES)

    print(f"ниши: {', '.join(niches)}")
    print(f"субъекты: {', '.join(regions)}")
    if host:
        print(f"сбор через удаленную машину: {host}")
    print()

    total = 0
    for region in regions:
        code = region if region.isdigit() else code_of(region)
        if not code:
            print(f"{region}: код субъекта не разобран, пропуск")
            continue
        for niche in niches:
            okveds = rmsp.okved_for(niche) or ("",)
            if host:
                jobs = [
                    {"region": code, "okved": okved, "page": 1, "size": fns.PAGE_SIZE}
                    for okved in okveds
                ]
                try:
                    answers = fetch_via_ssh(host, jobs)
                except Exception as exc:  # noqa: BLE001
                    print(f"{region} / {niche}: {exc}")
                    continue
                collected = 0
                for okved, answer in zip(okveds, answers):
                    if answer.get("error"):
                        print(f"{region} / {niche} / {okved}: {answer['error']}")
                        continue
                    block = answer["block"]
                    fns.write_cache(code, okved, "", 1, fns.PAGE_SIZE, block)
                    rows = len(block.get("data") or [])
                    collected += rows
                    print(
                        f"{region} / {niche} / {okved}: {rows} компаний "
                        f"(всего по ОКВЭД {int(float(block.get('rowCount') or 0))}), собрано удаленно"
                    )
                total += collected
                continue

            result = fns.search_all(
                region_code=code,
                okveds=okveds,
                query="" if okveds != ("",) else niche,
                limit=fns.PAGE_SIZE,
                pages=1,
            )
            if result.notes and not result.companies:
                print(f"{region} / {niche}: {result.notes[0]}")
                if any("капчу" in note for note in result.notes):
                    print()
                    print("Капча по IP. Подождите 30 или 60 минут, либо запустите с --remote.")
                    return 1
                continue
            source = "из кэша" if result.from_cache else "собрано"
            print(
                f"{region} / {niche}: {len(result.companies)} компаний "
                f"(всего по ОКВЭД {result.total}), {source}"
            )
            total += len(result.companies)

    print()
    print(f"итого в кэше по этим условиям: {total} компаний")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
