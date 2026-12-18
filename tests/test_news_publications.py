"""Проверки новостей: несколько публикаций, адаптеры, LLM-выключатель, хранилище."""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "webapp"))

from leadgen import news, news_ai, news_sources  # noqa: E402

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
    # 1. Несколько публикаций по компании.
    def searcher(query, limit=6):
        return [
            {"url": "https://www.kommersant.ru/doc/101", "title": "СИМБАТ открыл завод", "description": "12 декабря 2026"},
            {"url": "https://www.rbc.ru/business/2026/12/10/simbat", "title": "СИМБАТ привлёк кредит", "description": "10.12.2026"},
            {"url": "https://www.kommersant.ru/doc/101", "title": "СИМБАТ открыл завод", "description": "дубль"},
            {"url": "https://www.rusprofile.ru/id/1", "title": "СИМБАТ — реквизиты", "description": ""},
        ]

    items = news.find_publications("СИМБАТ", "", "", searcher=searcher)
    eq(len(items), 2, "найдены две разные публикации, дубль и агрегатор отсеяны")
    truthy(all(i["url"] for i in items), "у публикаций есть ссылки")

    # 2. Адаптеры: склейка, дедуп по URL, сбой одного не ломает остальные.
    def good(query, limit=5):
        return [{"url": "https://a.ru/news/1", "title": "A1", "description": ""},
                {"url": "https://a.ru/news/2", "title": "A2", "description": ""}]

    def broken(query, limit=5):
        raise RuntimeError("адаптер упал")

    merged = news_sources.search_all("x", 5, cfg={"news": {"adapters": ["good", "broken"]}},
                                     adapters={"good": good, "broken": broken})
    eq(len(merged), 2, "сбойный адаптер не помешал остальным")

    # 3. LLM-выключатель: без llm.enabled анализ не запускается.
    eq(news_ai.enabled({}), False, "LLM выключен по умолчанию")
    eq(news_ai.analyze({"title": "x", "url": "u"}, "Компания", {}), None,
       "без LLM публикация не классифицируется")

    # 4. Хранилище публикаций: запись, дедуп по URL, список.
    import store  # noqa: E402

    store.DB_PATH = Path(tempfile.mkdtemp()) / "news.sqlite3"
    store.init_db()
    with store.connect() as conn:
        cur = conn.execute(
            "INSERT INTO runs (query, area, pages, min_strength, status, created_at)"
            " VALUES ('', 'msk', 1, 'warm', 'done', datetime('now'))"
        )
        run_id = int(cur.lastrowid)
        cur = conn.execute(
            "INSERT INTO companies (run_id, name, domain) VALUES (?,?,?)",
            (run_id, "СИМБАТ", "simbat.ru"),
        )
        cid = int(cur.lastrowid)

    store.add_news_publication(cid, run_id, "СИМБАТ открыл завод", "https://a.ru/news/1",
                               source="news", snippet="...", published_at="2026-12-12")
    store.add_news_publication(cid, run_id, "СИМБАТ открыл завод", "https://a.ru/news/1",
                               source="news", event_type="открытие", analyzed=1)
    store.add_news_publication(cid, run_id, "СИМБАТ привлёк кредит", "https://a.ru/news/2",
                               source="news")
    pubs = store.list_news_publications(cid)
    eq(len(pubs), 2, "дубль по URL не создал вторую строку")
    truthy(any(p["event_type"] == "открытие" for p in pubs), "классификация ИИ сохранена")

    print(f"\nвсе проверки пройдены ({checks})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
