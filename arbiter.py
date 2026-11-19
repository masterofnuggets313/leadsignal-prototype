#!/usr/bin/env python3
"""CLI арбитра: собрать бандлы, принять вердикты модели, записать в базу.

    # 1. выгрузить бандлы текущего прогона
    python arbiter.py --run 3

    # 2. модель (сейчас — облачная, вручную) пишет вердикты в файл
    #    out/arbiter/verdicts.json

    # 3. проверить и записать
    python arbiter.py --apply out/arbiter/verdicts.json --model manual-cloud

    # посмотреть промпт по одной компании
    python arbiter.py --show 12

    # агент-детектив: модель сама решает, куда смотреть
    python arbiter.py --agent 12
    python arbiter.py --empty 5          # пять пустых карточек последнего прогона
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "webapp"))

from leadgen import agent as agent_mod  # noqa: E402
from leadgen.arbiter import (  # noqa: E402
    build_bundle,
    parse_verdicts,
    render_prompt,
    validate_verdict,
)
from store import get_lead, init_db, latest_run_id, list_leads, save_arbiter  # noqa: E402

OUT_DIR = BASE / "out" / "arbiter"
TRACE_DIR = BASE / "out" / "agent"


def cmd_dump(run_id: int) -> int:
    leads = list_leads(run_id)
    bundles = []
    for lead in leads:
        full = get_lead(lead["id"])
        if full:
            bundles.append(build_bundle(full))

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / "bundles.json"
    path.write_text(json.dumps(bundles, ensure_ascii=False, indent=2), encoding="utf-8")

    prompt_path = OUT_DIR / "prompt.md"
    prompt_path.write_text(
        "\n\n---\n\n".join(render_prompt(b) for b in bundles), encoding="utf-8"
    )

    print(f"компаний: {len(bundles)}")
    print(f"бандлы:   {path}")
    print(f"промпты:  {prompt_path}")
    print(f"\nдальше: модель пишет вердикты в {OUT_DIR / 'verdicts.json'},")
    print(f"потом:  python arbiter.py --apply {OUT_DIR / 'verdicts.json'}")
    return 0


def cmd_show(company_id: int) -> int:
    lead = get_lead(company_id)
    if not lead:
        print(f"компания {company_id} не найдена")
        return 1
    print(render_prompt(build_bundle(lead)))
    return 0


def cmd_apply(path: str, model: str) -> int:
    file = Path(path)
    if not file.exists():
        print(f"файл не найден: {file}")
        return 1

    verdicts = parse_verdicts(file.read_text(encoding="utf-8"))
    if not verdicts:
        print("в файле нет ни одного вердикта")
        return 1

    accepted = rejected = 0
    for verdict in verdicts:
        company_id = verdict.get("company_id")
        lead = get_lead(company_id) if isinstance(company_id, int) else None
        if not lead:
            print(f"  ✕ {company_id}: компании нет в базе")
            rejected += 1
            continue

        ok, error = validate_verdict(verdict, build_bundle(lead))
        if not ok:
            print(f"  ✕ {company_id} ({lead['name']}): {error}")
            rejected += 1
            continue

        save_arbiter(company_id, verdict, model=model)
        print(f"  ✓ {company_id} ({lead['name']}): {verdict['verdict']} "
              f"{verdict['confidence']:.2f}")
        accepted += 1

    print(f"\nпринято {accepted}, отклонено {rejected}")
    return 0 if accepted else 1


def _company_view(lead: dict) -> dict:
    """Строка из базы → то, что видит агент на старте.

    Людей и каналов здесь нет намеренно: если бы они были, агент пошёл бы
    перепроверять уже найденное. Его работа — искать там, где пусто.
    """
    return {
        "id": lead.get("id"),
        "name": lead.get("name", ""),
        "domain": lead.get("domain", ""),
        "site_url": lead.get("site_url", ""),
        "inn": lead.get("inn", ""),
        "legal_name": lead.get("legal_name", ""),
        "director_name": lead.get("director_name", ""),
        "director_post": lead.get("director_post", ""),
        "industry": lead.get("industry", ""),
        "size": lead.get("size", ""),
        "total_open": lead.get("total_open"),
        "roles": lead.get("roles", ""),
    }


def _agent_budget() -> agent_mod.Budget:
    """Бюджет из config.yaml. Значения по умолчанию — если секции нет."""
    try:
        from leadgen.pipeline import load_config

        cfg = (load_config() or {}).get("llm", {}).get("agent", {}) or {}
    except Exception:  # noqa: BLE001 — конфиг не должен мешать запуску
        cfg = {}
    return agent_mod.Budget(
        max_steps=int(cfg.get("max_steps", 12)),
        max_fetches=int(cfg.get("max_fetches", 8)),
        max_seconds=float(cfg.get("max_seconds", 180)),
    )


def _run_agent(company_ids: list[int]) -> int:
    model = agent_mod.build_model()
    if model is None:
        print("модель не подключена.")
        print("  задайте AGENT_MODEL, AGENT_BASE_URL и AGENT_API_KEY")
        print("  пример: AGENT_MODEL=deepseek-chat AGENT_BASE_URL=https://api.deepseek.com/v1")
        return 1

    found = 0
    for company_id in company_ids:
        lead = get_lead(company_id)
        if not lead:
            print(f"  ? {company_id}: нет в базе")
            continue

        runner = agent_mod.Agent(model, budget=_agent_budget(), trace_dir=TRACE_DIR)
        result = runner.explore(_company_view(lead))

        mark = "✓" if result["accepted"] else "·"
        final = result["final"] or {}
        person = (final.get("person") or {}).get("full_name", "—")
        channel = (final.get("channel") or {}).get("value", "—")
        print(
            f"  {mark} {company_id} {lead['name'][:28]:28} "
            f"шагов {result['steps']}, скачиваний {result['fetches']}: "
            f"{final.get('verdict', '—')} {person} {channel}"
        )
        if not result["accepted"] and result["reject_reason"]:
            print(f"      отклонено: {result['reject_reason']}")
        if result["accepted"]:
            found += 1

    print(f"\nпринято {found} из {len(company_ids)}; следы в {TRACE_DIR}")
    return 0 if found else 1


def cmd_agent(company_id: int) -> int:
    return _run_agent([company_id])


def cmd_empty(limit: int) -> int:
    """Пустые карточки последнего прогона — то, где сценарий не дошёл."""
    run_id = latest_run_id()
    if not run_id:
        print("прогонов ещё нет")
        return 1
    empty = [lead["id"] for lead in list_leads(run_id) if not lead.get("people")]
    if not empty:
        print("пустых карточек нет")
        return 0
    print(f"пустых карточек: {len(empty)}, беру первые {min(limit, len(empty))}")
    return _run_agent(empty[:limit])


def main() -> int:
    parser = argparse.ArgumentParser(description="LLM-арбитр лидогенерации")
    parser.add_argument("--run", type=int, help="id прогона: выгрузить бандлы")
    parser.add_argument("--show", type=int, metavar="COMPANY_ID", help="промпт одной компании")
    parser.add_argument("--apply", metavar="FILE", help="записать вердикты из файла")
    parser.add_argument("--model", default="manual", help="метка модели для журнала")
    parser.add_argument("--agent", type=int, metavar="COMPANY_ID", help="агент-детектив по компании")
    parser.add_argument("--empty", type=int, metavar="N", help="агент по N пустым карточкам")
    args = parser.parse_args()

    init_db()

    if args.show:
        return cmd_show(args.show)
    if args.apply:
        return cmd_apply(args.apply, args.model)
    if args.agent:
        return cmd_agent(args.agent)
    if args.empty:
        return cmd_empty(args.empty)
    run_id = args.run or latest_run_id()
    if not run_id:
        print("прогонов ещё нет")
        return 1
    return cmd_dump(run_id)


if __name__ == "__main__":
    raise SystemExit(main())
