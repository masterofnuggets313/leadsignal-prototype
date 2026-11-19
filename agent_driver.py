#!/usr/bin/env python3
"""Ручной драйвер агента: цикл работает, когда модели ещё нет.

Зачем. Агент умеет ходить по сети и проверять свои находки, но решение «куда
смотреть дальше» принимает модель. Пока ключа нет, эту роль выполняет
человек — или ассистент. Драйвер даёт ровно то же самое, но по шагам:

    python agent_driver.py state 12                 # что видит модель
    python agent_driver.py act 12 fetch url=https://acme.ru/team
    python agent_driver.py act 12 search query="acme команда"
    python agent_driver.py final 12 --file out/agent/12.final.json
    python agent_driver.py save 12                  # записать в базу
    python agent_driver.py show 12                  # журнал сеанса
    python agent_driver.py report                   # сводка по всем сеансам

Почему это не костыль. Ходы исполняет `agent.execute_step` — та же функция,
что и в автоматическом цикле, с теми же охранниками: бюджет, проверка адреса,
запрет повторного скачивания, проверка доказательности. Когда появится ключ,
`python arbiter.py --agent 12` пойдёт по тем же рельсам, и разницы в
результате быть не должно. Ручной режим — это второй бэкенд модели, а не
другая программа.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "webapp"))

from leadgen import agent as ag  # noqa: E402
from leadgen.models import Channel, Company, Evidence, Person  # noqa: E402
from leadgen.pipeline import load_config  # noqa: E402
from leadgen.resolve import build_resolution  # noqa: E402
from store import add_person, get_lead, init_db  # noqa: E402

SESSIONS = BASE / "out" / "agent" / "sessions"
FETCH_TOOLS = {"fetch", "render", "archive"}


def session_path(company_id: int) -> Path:
    return SESSIONS / f"{company_id}.json"


def load_session(company_id: int) -> dict:
    path = session_path(company_id)
    if not path.exists():
        return {"company_id": company_id, "company": {}, "steps": [], "final": None,
                "accepted": False, "reject_reason": ""}
    return json.loads(path.read_text(encoding="utf-8"))


def save_session(session: dict) -> None:
    SESSIONS.mkdir(parents=True, exist_ok=True)
    path = session_path(int(session["company_id"]))
    path.write_text(json.dumps(session, ensure_ascii=False, indent=2), encoding="utf-8")


def company_view(company_id: int) -> dict:
    """Строка из базы → стартовое состояние агента."""
    lead = get_lead(company_id)
    if not lead:
        raise SystemExit(f"компании {company_id} нет в базе")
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


def budget_for(steps: list[dict]) -> ag.Budget:
    """Бюджет продолжается, а не начинается заново на каждый вызов.

    Иначе `act` в цикле обходил бы потолок: десять запусков по одному шагу —
    это десять шагов, а не один.
    """
    budget = ag.Budget()
    budget.steps_used = len(steps)
    budget.fetches_used = sum(1 for s in steps if s.get("tool") in FETCH_TOOLS)
    return budget


def cmd_state(args: argparse.Namespace) -> int:
    session = load_session(args.company_id)
    if not session.get("company"):
        session["company"] = company_view(args.company_id)
        save_session(session)

    view = {
        "company": session["company"],
        "tools": [t.as_menu() for t in ag.build_tools().values()],
        "steps": [
            {
                "n": s["n"],
                "tool": s["tool"],
                "args": s["args"],
                "ok": s["ok"],
                "note": s["note"],
                "text": (s.get("text") or "")[:2000],
                "links": (s.get("links") or [])[:8],
            }
            for s in session["steps"]
        ],
        "budget": budget_for(session["steps"]).view(),
    }
    print(ag.render_view(view))
    return 0


def cmd_act(args: argparse.Namespace) -> int:
    session = load_session(args.company_id)
    if not session.get("company"):
        session["company"] = company_view(args.company_id)
    if session.get("final"):
        print("сеанс уже закрыт итогом; начните заново: rm "
              f"{session_path(args.company_id)}")
        return 1

    params = {}
    for pair in args.params:
        if "=" not in pair:
            print(f"аргумент {pair!r} не в формате key=value")
            return 2
        key, value = pair.split("=", 1)
        params[key.strip()] = value

    ledger = ag.ledger_load(session["steps"])
    step = ag.execute_step(ledger, ag.build_tools(), budget_for(session["steps"]),
                           {"tool": args.tool, "args": params})
    session["steps"] = ag.ledger_dump(ledger)
    save_session(session)

    print(f"#{step.n} {step.tool} → {'ok' if step.ok else 'нет'}: {step.note}")
    if step.text:
        print("---")
        if len(step.text) <= 1600:
            print(step.text)
        else:
            # Хвост важнее середины: контакты и подвал всегда в конце.
            print(step.text[:1100])
            print(f"\n[... пропущено {len(step.text) - 1500} символов ...]\n")
            print(step.text[-400:])
    if step.links:
        print("--- ссылки ---")
        for link in step.links[:8]:
            print(f"  {link.get('url', '')} — {link.get('title', '')[:70]}")
    left = budget_for(session["steps"]).view()
    print(f"--- осталось: шагов {left['steps_left']}, скачиваний {left['fetches_left']}")
    return 0 if step.ok else 1


def cmd_final(args: argparse.Namespace) -> int:
    session = load_session(args.company_id)
    if args.file:
        raw = Path(args.file).read_text(encoding="utf-8")
    else:
        raw = args.json or sys.stdin.read()
    try:
        final = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"это не JSON: {exc}")
        return 2
    if "final" in final and isinstance(final["final"], dict):
        final = final["final"]

    ledger = ag.ledger_load(session["steps"])
    ok, error = ag.validate_findings(final, ledger)
    session["final"] = final
    session["accepted"] = ok
    session["reject_reason"] = error
    save_session(session)

    if not ok:
        print(f"отклонено: {error}")
        return 1
    print(f"принято: {final.get('verdict')} — {error or 'ок'}")
    return 0


def cmd_save(args: argparse.Namespace) -> int:
    """Записать принятый итог в базу: человек, каналы, доказательство."""
    session = load_session(args.company_id)
    if not session.get("accepted") or not session.get("final"):
        print("сохранять нечего: итог не принят. Сначала `final`.")
        return 1

    final = session["final"]
    person_data = final.get("person") or {}
    channel_data = final.get("channel") or {}
    source_url = final.get("source_url", "")

    lead = get_lead(args.company_id)
    company = Company(
        name=lead.get("name", ""),
        site=lead.get("domain", ""),
        inn=lead.get("inn", ""),
    )
    person = Person(
        full_name=person_data.get("full_name", ""),
        role=person_data.get("role", ""),
        role_class="decision_maker",
        company=company.name,
        evidence=[Evidence(source_kind="agent", url=source_url,
                           quote=(final.get("reasoning") or "")[:200])],
        channels=[
            Channel(
                kind=channel_data.get("kind", ""),
                value=channel_data.get("value", ""),
                source_kind="agent",
                source_url=source_url,
                is_valid=True,
                strength=2,
                check_note="найдено агентом, проверено по тексту страницы",
            )
        ],
    )
    resolution = build_resolution(company, [person], load_config())
    resolution.reasons.append("найдено агентом-детективом")
    person_id = add_person(args.company_id, person, resolution)

    print(f"записан человек #{person_id}: {person.full_name} — "
          f"{channel_data.get('kind')}:{channel_data.get('value')}")
    print(f"score {resolution.score:.2f}, вердикт {resolution.verdict} "
          f"(источник один — по правилам выше 'unknown' не поднимается)")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    session = load_session(args.company_id)
    if not session["steps"]:
        print("сеанс пуст")
        return 1
    for step in session["steps"]:
        mark = "ok " if step["ok"] else "нет"
        print(f"#{step['n']:2} {mark} {step['tool']:14} "
              f"{json.dumps(step['args'], ensure_ascii=False)[:60]}")
        print(f"        {step['note'][:100]}")
    final = session.get("final")
    if final:
        print(f"\nитог: {final.get('verdict')} "
              f"{'принят' if session.get('accepted') else 'отклонён'}")
        if session.get("reject_reason"):
            print(f"  причина: {session['reject_reason']}")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    """Сводка: сколько компаний закрыто, за сколько шагов, сколько отказов."""
    if not SESSIONS.exists():
        print("сеансов ещё нет")
        return 1

    rows = []
    for path in sorted(SESSIONS.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        final = data.get("final") or {}
        rows.append(
            {
                "id": data.get("company_id"),
                "name": (data.get("company") or {}).get("name", ""),
                "steps": len(data.get("steps", [])),
                "fetches": sum(1 for s in data.get("steps", [])
                               if s.get("tool") in FETCH_TOOLS),
                "verdict": final.get("verdict", "—"),
                "person": (final.get("person") or {}).get("full_name", ""),
                "channel": (final.get("channel") or {}).get("value", ""),
                "accepted": bool(data.get("accepted")),
            }
        )

    if not rows:
        print("сеансов ещё нет")
        return 1

    print(f"{'id':>4} {'компания':30} {'шагов':>6} {'скач':>5}  итог")
    for row in rows:
        print(f"{row['id']:>4} {row['name'][:30]:30} {row['steps']:>6} {row['fetches']:>5}  "
              f"{row['verdict']}{' ✓' if row['accepted'] else ''} {row['person']} {row['channel']}")

    accepted = sum(1 for r in rows if r["accepted"])
    with_person = sum(1 for r in rows if r["person"])
    print(f"\nсеансов {len(rows)}, принято {accepted}, с человеком {with_person}")
    if rows:
        print(f"в среднем шагов {sum(r['steps'] for r in rows) / len(rows):.1f}, "
              f"скачиваний {sum(r['fetches'] for r in rows) / len(rows):.1f}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Ручной драйвер агента-детектива")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_state = sub.add_parser("state", help="состояние, которое видит модель")
    p_state.add_argument("company_id", type=int)
    p_state.set_defaults(func=cmd_state)

    p_act = sub.add_parser("act", help="выполнить один ход")
    p_act.add_argument("company_id", type=int)
    p_act.add_argument("tool")
    p_act.add_argument("params", nargs="*", help="key=value")
    p_act.set_defaults(func=cmd_act)

    p_final = sub.add_parser("final", help="проверить и записать итог")
    p_final.add_argument("company_id", type=int)
    p_final.add_argument("--file")
    p_final.add_argument("--json")
    p_final.set_defaults(func=cmd_final)

    p_save = sub.add_parser("save", help="записать итог в базу")
    p_save.add_argument("company_id", type=int)
    p_save.set_defaults(func=cmd_save)

    p_show = sub.add_parser("show", help="журнал сеанса")
    p_show.add_argument("company_id", type=int)
    p_show.set_defaults(func=cmd_show)

    p_report = sub.add_parser("report", help="сводка по сеансам")
    p_report.set_defaults(func=cmd_report)

    args = parser.parse_args()
    init_db()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
