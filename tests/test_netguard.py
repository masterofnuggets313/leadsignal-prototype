"""Проверки сетевого охранника: проверка адреса и редиректов.

Закрывают конкретную дыру. Раньше проверялся только начальный адрес, а дальше
стоял `requests.get(..., allow_redirects=True)`: публичный URL мог отдать
`302 → http://127.0.0.1:8000/`, и агент попадал в наш же веб-интерфейс или в
метаданные облака. Проверка на каждом хопе стоит одного запроса и закрывает
этот путь.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from leadgen import netguard  # noqa: E402


class FakeResponse:
    def __init__(self, status: int = 200, location: str = ""):
        self.status_code = status
        self.headers = {"location": location} if location else {}
        self.text = "ok"

    @property
    def is_redirect(self) -> bool:
        return 300 <= self.status_code < 400 and bool(self.headers.get("location"))


def main() -> int:
    checks: list[tuple[str, bool]] = []

    # --- что отклоняется сразу -------------------------------------------
    for bad, why in [
        ("http://127.0.0.1:8000/api/leads", "петля"),
        ("http://localhost/", "localhost"),
        ("http://169.254.169.254/latest/meta-data/", "метаданные облака"),
        ("http://10.1.2.3/", "приватная сеть"),
        ("http://192.168.0.1/", "домашняя сеть"),
        ("file:///etc/passwd", "файл"),
        ("https://user:pass@acme.ru/", "учётные данные"),
        ("ftp://acme.ru/", "не http"),
    ]:
        ok, reason = netguard.check_url(bad)
        checks.append((f"отклонено: {why}", not ok and bool(reason)))

    ok, _ = netguard.check_url("https://example.com/team")
    checks.append(("публичный адрес пропущен", ok))

    # --- редирект внутрь периметра ---------------------------------------
    calls: list[str] = []
    import requests

    def fake_get(url, **kwargs):
        calls.append(url)
        return FakeResponse(302, "http://127.0.0.1:8000/api/base")

    original_get = requests.get
    requests.get = fake_get
    try:
        result = netguard.safe_get("https://example.com/redir")
    finally:
        requests.get = original_get

    checks.append(("редирект внутрь периметра не выполнен", result is None))
    checks.append(("второй запрос не отправлялся", len(calls) == 1))

    # --- обычный ответ проходит ------------------------------------------
    calls.clear()

    def ok_get(url, **kwargs):
        calls.append(url)
        return FakeResponse(200)

    requests.get = ok_get
    try:
        result = netguard.safe_get("https://example.com/")
    finally:
        requests.get = original_get

    checks.append(("обычный ответ возвращён", result is not None and result.status_code == 200))

    # --- цепочка редиректов наружу разрешена ------------------------------
    calls.clear()
    chain = ["https://example.com/a", "https://example.com/b"]

    def chain_get(url, **kwargs):
        calls.append(url)
        if url.endswith("/a"):
            return FakeResponse(301, "https://example.com/b")
        return FakeResponse(200)

    requests.get = chain_get
    try:
        result = netguard.safe_get("https://example.com/a")
    finally:
        requests.get = original_get

    checks.append(("цепочка наружу пройдена", result is not None and result.status_code == 200))
    checks.append(("оба хопа проверены", len(calls) == 2))

    # --- зацикленный редирект не вечен ------------------------------------
    calls.clear()
    requests.get = lambda url, **kw: (calls.append(url), FakeResponse(302, url))[1]
    try:
        result = netguard.safe_get("https://example.com/loop")
    finally:
        requests.get = original_get

    checks.append(("цикл редиректов оборван", result is None))
    checks.append(("хопов не больше лимита", len(calls) <= netguard.MAX_HOPS + 1))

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
