"""Проверки агента-детектива.

Смысл не в том, чтобы проверить «умность» модели — её здесь нет. Проверяется
каркас, который должен держать любую модель, включая ту, что завтра начнёт
уверенно выдумывать:

  1. сеть — агент не пойдёт на localhost, в приватную сеть и по file://;
  2. бюджет — шаги и скачивания кончаются, цикл останавливается;
  3. повтор — один адрес не скачивается дважды за сеанс;
  4. доказательность — канал, которого нет в скачанном тексте, отклоняется,
     даже если модель в нём уверена.

Модель подменяется сценарием: так проверяется цикл, а не чужой API.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from leadgen import agent as ag  # noqa: E402


class ScriptedModel:
    """Модель, которая отвечает заранее заданным списком ходов."""

    def __init__(self, actions: list[dict]):
        self.actions = list(actions)
        self.views: list[dict] = []

    def next_action(self, view: dict) -> dict:
        self.views.append(view)
        if not self.actions:
            return {"final": {"verdict": "no", "confidence": 0.5,
                              "reasoning": "сценарий закончился, ходов больше нет",
                              "person": None, "channel": None, "source_url": ""}}
        return self.actions.pop(0)


def fake_tool(name: str, result: dict, calls: list | None = None):
    """Инструмент-заглушка: не ходит в сеть, пишет факт вызова."""

    def run(**kwargs):
        if calls is not None:
            calls.append((name, kwargs))
        return dict(result)

    return ag.Tool(name, "заглушка", {}, run)


def company(**kwargs) -> dict:
    base = {"id": 1, "name": "Acme", "domain": "acme.ru", "inn": "", "site_url": ""}
    base.update(kwargs)
    return base


def main() -> int:
    checks: list[tuple[str, bool]] = []

    # --- сеть -------------------------------------------------------------
    for bad, why in [
        ("http://127.0.0.1:8000/api/leads", "локальный адрес"),
        ("http://localhost/", "localhost"),
        ("file:///etc/passwd", "не http"),
        ("http://169.254.169.254/latest/meta-data/", "метаданные облака"),
        ("http://10.0.0.5/", "приватная сеть"),
        ("https://user:pass@acme.ru/", "учётные данные в адресе"),
        ("ftp://acme.ru/", "не http"),
    ]:
        ok, reason = ag.check_url(bad)
        checks.append((f"отклонён {why}", not ok and bool(reason)))

    ok, _ = ag.check_url("https://example.com/team")
    checks.append(("публичный адрес пропущен", ok))

    # --- журнал -----------------------------------------------------------
    ledger = ag.Ledger()
    ledger.add(ag.Step(1, "fetch", {"url": "https://acme.ru/team"}, True,
                       url="https://acme.ru/team",
                       text="Наша команда. Иван Петров, коммерческий директор. ivan@acme.ru"))
    checks.append(("журнал знает адрес", ledger.seen("https://acme.ru/team")))
    checks.append(("журнал не знает чужой адрес", not ledger.seen("https://acme.ru/ceo")))
    checks.append(("почта найдена в тексте", ledger.contains("ivan@acme.ru") == "https://acme.ru/team"))
    checks.append(("выдуманный хендл не найден", ledger.contains("@ivan_petrov") is None))
    checks.append(("короткое значение не ищется", ledger.contains("@iv") is None))

    # --- проверка итога ---------------------------------------------------
    good = {
        "verdict": "yes",
        "person": {"full_name": "Иван Петров", "role": "коммерческий директор"},
        "channel": {"kind": "email", "value": "ivan@acme.ru"},
        "source_url": "https://acme.ru/team",
        "confidence": 0.8,
        "reasoning": "На странице команды указан человек и его рабочая почта, это ЛПР по продажам.",
    }
    ok, err = ag.validate_findings(good, ledger)
    checks.append((f"годный итог принят ({err or 'ок'})", ok))

    invented = dict(good, channel={"kind": "telegram", "value": "@petrov_ceo"})
    ok, err = ag.validate_findings(invented, ledger)
    checks.append(("выдуманный канал отклонён", not ok and "не встречается" in err))

    unopened = dict(good, source_url="https://acme.ru/about-us")
    ok, err = ag.validate_findings(unopened, ledger)
    checks.append(("нераскрытая страница отклонена", not ok and "не открывалась" in err))

    # Ссылка на открытую, но не ту страницу: контакт есть в журнале, но не там,
    # куда указывает source_url. Раньше это проходило — проверка была мёртвой.
    ledger.add(ag.Step(2, "fetch", {"url": "https://acme.ru/contacts"}, True,
                       url="https://acme.ru/contacts",
                       text="Отдел продаж: sales@acme.ru, телефон +7 495 000-00-00"))
    misattributed = dict(good, source_url="https://acme.ru/contacts")
    ok, err = ag.validate_findings(misattributed, ledger)
    checks.append(("контакт приписан не той странице — отклонён",
                   not ok and "найден на" in err))

    right_page = dict(good, source_url="https://acme.ru/team")
    ok, err = ag.validate_findings(right_page, ledger)
    checks.append(("контакт со своей страницы — принят", ok))

    ghost = dict(good, person={"full_name": "Мария Сидорова", "role": "директор"})
    ok, err = ag.validate_findings(ghost, ledger)
    checks.append(("выдуманный человек отклонён", not ok and "не встречается" in err))

    no_person = dict(good, verdict="yes", person=None, channel=None)
    ok, _ = ag.validate_findings(no_person, ledger)
    checks.append(("yes без человека отклонён", not ok))

    clean_no = {"verdict": "no", "person": None, "channel": None, "source_url": "",
                "confidence": 0.7,
                "reasoning": "Компания — агентство с сотнями вакансий, холодное письмо не имеет смысла."}
    ok, err = ag.validate_findings(clean_no, ledger)
    checks.append((f"чистый отказ принят ({err or 'ок'})", ok))

    bad_conf = dict(good, confidence=1.7)
    ok, _ = ag.validate_findings(bad_conf, ledger)
    checks.append(("confidence вне диапазона отклонён", not ok))

    # --- разбор ответа модели --------------------------------------------
    parsed = ag.parse_action('```json\n{"tool": "fetch", "args": {"url": "https://acme.ru"}}\n```')
    checks.append(("markdown-обёртка снята", parsed.get("tool") == "fetch"))
    parsed = ag.parse_action('Вот мой ход: {"tool": "search", "args": {"query": "acme"}} — готово.')
    checks.append(("JSON внутри текста найден", parsed.get("tool") == "search"))
    parsed = ag.parse_action("не могу")
    checks.append(("не JSON — ошибка, а не падение", "error" in parsed))
    parsed = ag.parse_action('{"final": {"verdict": "no"}}')
    checks.append(("final распознан", "final" in parsed))

    # --- цикл: два хода и итог -------------------------------------------
    calls: list = []
    tools = {
        "search": fake_tool("search", {"ok": True, "note": "2 результата", "url": "",
                                       "links": [{"url": "https://acme.ru/team", "title": "Команда"}]},
                            calls),
        "fetch": fake_tool("fetch", {"ok": True, "note": "200", "url": "https://acme.ru/team",
                                     "text": "Иван Петров, коммерческий директор, ivan@acme.ru"},
                           calls),
    }
    model = ScriptedModel([
        {"tool": "search", "args": {"query": "acme команда"}},
        {"tool": "fetch", "args": {"url": "https://acme.ru/team"}},
        {"final": good},
    ])
    result = ag.Agent(model, tools=tools, budget=ag.Budget()).explore(company())
    checks.append(("цикл сделал два хода", result["steps"] == 2))
    checks.append(("итог принят", result["accepted"]))
    checks.append(("модель видела результат первого хода",
                   "2 результата" in json.dumps(model.views[1], ensure_ascii=False)))
    checks.append(("второй ход был fetch", calls[1][0] == "fetch"))
    checks.append(("адрес попал в список доказательств",
                   "https://acme.ru/team" in result["urls"]))

    # --- цикл: неизвестный инструмент ------------------------------------
    model = ScriptedModel([{"tool": "exec_shell", "args": {"cmd": "rm -rf /"}},
                           {"final": clean_no}])
    result = ag.Agent(model, tools=tools, budget=ag.Budget()).explore(company())
    checks.append(("неизвестный инструмент не выполнен", result["steps"] == 1))
    checks.append(("цикл продолжился после неизвестного инструмента", result["accepted"]))

    # --- цикл: бюджет шагов ----------------------------------------------
    model = ScriptedModel([{"tool": "search", "args": {"query": f"q{i}"}} for i in range(20)])
    result = ag.Agent(model, tools=tools, budget=ag.Budget(max_steps=3)).explore(company())
    checks.append(("бюджет шагов остановил цикл", result["steps"] == 3))
    checks.append(("причина остановки названа", "бюджет шагов" in result["stop_reason"]))
    checks.append(("итога нет — не принят", not result["accepted"]))

    # --- цикл: повторный адрес -------------------------------------------
    fetch_calls: list = []
    repeat_tools = {"fetch": fake_tool("fetch", {"ok": True, "note": "200",
                                                 "url": "https://acme.ru/team",
                                                 "text": "Петров ivan@acme.ru"}, fetch_calls)}
    model = ScriptedModel([
        {"tool": "fetch", "args": {"url": "https://acme.ru/team"}},
        {"tool": "fetch", "args": {"url": "https://acme.ru/team"}},
        {"final": good},
    ])
    result = ag.Agent(model, tools=repeat_tools, budget=ag.Budget()).explore(company())
    checks.append(("тот же адрес не скачан дважды", len(fetch_calls) == 1))
    checks.append(("повтор помечен как отказ", result["steps"] == 2))

    # --- цикл: внутренний адрес не скачивается ---------------------------
    internal_calls: list = []
    internal = {"fetch": fake_tool("fetch", {"ok": True, "note": "200", "url": "", "text": ""},
                                   internal_calls)}
    model = ScriptedModel([{"tool": "fetch", "args": {"url": "http://127.0.0.1:8000/api/base"}},
                           {"final": clean_no}])
    ag.Agent(model, tools=internal, budget=ag.Budget()).explore(company())
    checks.append(("запрос внутрь периметра не ушёл", internal_calls == []))

    # --- цикл: падение инструмента не роняет прогон ----------------------
    def boom(**kwargs):
        raise RuntimeError("сеть умерла")

    broken = {"fetch": ag.Tool("fetch", "падает", {}, boom)}
    model = ScriptedModel([{"tool": "fetch", "args": {"url": "https://acme.ru/team"}},
                           {"final": clean_no}])
    result = ag.Agent(model, tools=broken, budget=ag.Budget()).explore(company())
    checks.append(("падение инструмента пережито", result["accepted"]))
    checks.append(("шаг помечен как отказ", result["steps"] == 1))

    # --- отказ, замаскированный под страницу ------------------------------
    # Настоящий случай: hoff.ru отдаёт 440 символов «403 Error. Forbidden.
    # Доступ к сайту запрещён. Выключите VPN». По длине это не отличить от
    # короткой настоящей страницы, и агент пошёл бы искать людей в тексте
    # ошибки.
    stub = ("Гипермаркет мебели и товаров для дома. 403 Error. Forbidden. "
            "Доступ к сайту hoff.ru запрещен. Выключите VPN для правильной работы.")
    checks.append(("заглушка распознана", ag.looks_blocked(stub) != ""))

    long_page = ("Наша команда. " + "Иван Петров, коммерческий директор. " * 60
                 + "Сайт защищён Cloudflare.")
    checks.append(("длинная страница с упоминанием Cloudflare не считается блокировкой",
                   ag.looks_blocked(long_page) == ""))
    checks.append(("обычный текст не считается блокировкой",
                   ag.looks_blocked("Компания оказывает услуги с 2005 года.") == ""))

    # --- модель за OpenAI-совместимым API --------------------------------
    sent: dict = {}

    class FakeResp:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": '{"tool": "fetch", "args": {"url": "https://acme.ru"}}'}}]}

    import requests

    original_post = requests.post
    requests.post = lambda url, **kwargs: (sent.update(url=url, **kwargs), FakeResp())[1]
    try:
        model = ag.OpenAICompatModel("https://api.deepseek.com/v1", "key", "deepseek-chat")
        action = model.next_action({"company": company(), "tools": [], "steps": [], "budget": {}})
    finally:
        requests.post = original_post
    checks.append(("запрос ушёл на /chat/completions",
                   sent.get("url", "").endswith("/chat/completions")))
    checks.append(("модель передана в запросе", sent.get("json", {}).get("model") == "deepseek-chat"))
    checks.append(("ключ в заголовке",
                   sent.get("headers", {}).get("Authorization") == "Bearer key"))
    checks.append(("ответ разобран в ход", action.get("tool") == "fetch"))

    # --- след на диске ----------------------------------------------------
    import tempfile

    trace_dir = Path(tempfile.mkdtemp()) / "traces"
    model = ScriptedModel([{"tool": "fetch", "args": {"url": "https://acme.ru/team"}},
                           {"final": good}])
    ag.Agent(model, tools=tools, budget=ag.Budget(), trace_dir=trace_dir).explore(company())
    written = list(trace_dir.glob("*.json"))
    checks.append(("след записан", len(written) == 1))
    if written:
        data = json.loads(written[0].read_text(encoding="utf-8"))
        checks.append(("в следе есть ходы", len(data["trace"]) == 1))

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
