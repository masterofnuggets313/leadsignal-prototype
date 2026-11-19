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
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "webapp"))

from leadgen.arbiter import (  # noqa: E402
    build_bundle,
    parse_verdicts,
    render_prompt,
    validate_verdict,
)
from store import get_lead, init_db, latest_run_id, list_leads, save_arbiter  # noqa: E402

OUT_DIR = BASE / "out" / "arbiter"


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


def main() -> int:
    parser = argparse.ArgumentParser(description="LLM-арбитр лидогенерации")
    parser.add_argument("--run", type=int, help="id прогона: выгрузить бандлы")
    parser.add_argument("--show", type=int, metavar="COMPANY_ID", help="промпт одной компании")
    parser.add_argument("--apply", metavar="FILE", help="записать вердикты из файла")
    parser.add_argument("--model", default="manual", help="метка модели для журнала")
    args = parser.parse_args()

    init_db()

    if args.show:
        return cmd_show(args.show)
    if args.apply:
        return cmd_apply(args.apply, args.model)
    run_id = args.run or latest_run_id()
    if not run_id:
        print("прогонов ещё нет")
        return 1
    return cmd_dump(run_id)


if __name__ == "__main__":
    raise SystemExit(main())
