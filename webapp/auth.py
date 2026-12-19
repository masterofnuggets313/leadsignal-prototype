"""Вход в продукт: учётные записи, сессия, защита маршрутов.

Зачем своя авторизация, а не готовая. Здесь нет регистрации, восстановления
пароля и ролей: заказчик получает доступ от нас, по одной ссылке и одному
паролю. Всё, что нужно, — список адресов, хеши паролей и подписанная кука.
Тянуть ради этого FastAPI-Users с базой и миграциями дороже, чем написать
сто строк и понимать в них каждую.

Что важно и почему именно так:

  * Пароль не хранится и не может быть восстановлен. PBKDF2-HMAC-SHA256,
    200 тысяч итераций, своя соль на пользователя. Пароль генерируется
    случайным и показывается один раз — при создании.
  * Кука подписана, а не зашифрована. Внутри только адрес и время выдачи,
    секретов там нет. Подпись не даёт подделать адрес.
  * Секрет подписи живёт в файле рядом с базой, а не в коде и не в git.
    Меняется — все сессии разом становятся недействительными, и это
    единственный способ выкинуть всех сразу.
  * Перебор ограничен по адресу почты: восемь промахов за пятнадцать минут
    и вход закрывается до конца окна. Без этого пароль из двенадцати
    символов подбирается скриптом за ночь.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import re
import secrets
import time
from pathlib import Path

log = logging.getLogger(__name__)

COOKIE_NAME = "ls_session"
SESSION_TTL = 30 * 24 * 3600  # 30 дней: заказчик не должен логиниться каждую неделю
PBKDF2_ROUNDS = 200_000
MIN_PASSWORD = 8

# Файл секрета лежит рядом с базой и не попадает в git: он в .gitignore
# вместе с остальными локальными данными.
_FALLBACK_SECRET: bytes | None = None
SECRET_PATH = Path(__file__).resolve().parent / "session.key"

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    email        TEXT PRIMARY KEY,
    password     TEXT NOT NULL,
    note         TEXT DEFAULT '',
    created_at   TEXT NOT NULL,
    last_login_at TEXT DEFAULT ''
);
"""

# Провалы входа: ключ — адрес почты, значение — список меток времени.
_FAILS: dict[str, list[float]] = {}
FAIL_WINDOW = 15 * 60
FAIL_LIMIT = 8


def _secret() -> bytes:
    """Ключ подписи куки. Создаётся один раз, права 600."""
    env = os.environ.get("LEADSIGNAL_SECRET", "").strip()
    if env:
        return env.encode("utf-8")
    try:
        if SECRET_PATH.exists():
            return SECRET_PATH.read_bytes()
    except OSError as exc:
        log.warning("auth: не прочитал ключ сессии: %s", exc)
    global _FALLBACK_SECRET
    if _FALLBACK_SECRET is not None:
        return _FALLBACK_SECRET
    value = secrets.token_bytes(32)
    try:
        SECRET_PATH.write_bytes(value)
        os.chmod(SECRET_PATH, 0o600)
    except OSError as exc:
        log.warning("auth: не сохранил ключ сессии: %s", exc)
        _FALLBACK_SECRET = value
    return value


def init() -> None:
    """Создать таблицу пользователей. Вызывается на старте приложения."""
    import store

    with store.connect() as conn:
        conn.executescript(SCHEMA)


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def valid_email(email: str) -> bool:
    return bool(_EMAIL_RE.match(normalize_email(email)))


def hash_password(password: str) -> str:
    """PBKDF2 с солью. Формат: pbkdf2$итерации$соль$хеш (всё в base64)."""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ROUNDS)
    return "pbkdf2${}${}${}".format(
        PBKDF2_ROUNDS,
        base64.b64encode(salt).decode("ascii"),
        base64.b64encode(digest).decode("ascii"),
    )


def verify_password(password: str, stored: str) -> bool:
    """Сверка пароля. Сравнение постоянное по времени, чтобы не подсказывать."""
    try:
        algo, rounds, salt_b64, hash_b64 = (stored or "").split("$", 3)
        if algo != "pbkdf2":
            return False
        salt = base64.b64decode(salt_b64)
        want = base64.b64decode(hash_b64)
        got = hashlib.pbkdf2_hmac(
            "sha256", (password or "").encode("utf-8"), salt, int(rounds)
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, want)


def generate_password() -> str:
    """Пароль, который можно продиктовать по телефону.

    Без похожих символов (0/O, 1/l/I): заказчик будет вводить его руками
    с чужого экрана, и каждая неоднозначная буква — это второй звонок.
    """
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    while True:
        value = "".join(secrets.choice(alphabet) for _ in range(12))
        if any(c.isdigit() for c in value) and any(c.isalpha() for c in value):
            return value


def add_user(email: str, password: str = "", note: str = "") -> str:
    """Завести доступ. Возвращает пароль: если не задан — сгенерированный."""
    import store

    email = normalize_email(email)
    if not valid_email(email):
        raise ValueError(f"не похоже на адрес почты: {email!r}")
    password = password or generate_password()
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"пароль короче {MIN_PASSWORD} символов")

    with store.connect() as conn:
        exists = conn.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone()
        if exists:
            conn.execute(
                "UPDATE users SET password = ?, note = ? WHERE email = ?",
                (hash_password(password), note, email),
            )
        else:
            conn.execute(
                "INSERT INTO users (email, password, note, created_at)"
                " VALUES (?,?,?,datetime('now'))",
                (email, hash_password(password), note),
            )
    return password


def set_password(email: str, password: str = "") -> str:
    return add_user(email, password)


def list_users() -> list[dict]:
    import store

    with store.connect() as conn:
        rows = conn.execute(
            "SELECT email, note, created_at, last_login_at FROM users ORDER BY email"
        ).fetchall()
    return [dict(row) for row in rows]


def delete_user(email: str) -> bool:
    import store

    with store.connect() as conn:
        cur = conn.execute("DELETE FROM users WHERE email = ?", (normalize_email(email),))
    return bool(cur.rowcount)


def _pwd_tag(stored: str) -> str:
    """Короткая метка пароля. Меняется пароль — метка другая, кука мертва.

    Это заменяет таблицу сессий: не нужно хранить сами сессии и чистить их,
    но смена пароля и удаление доступа действительно выкидывают человека,
    а не «когда-нибудь через тридцать дней».
    """
    return hashlib.sha256((stored or "").encode("utf-8")).hexdigest()[:12]


def _sign(payload: str) -> str:
    return base64.urlsafe_b64encode(
        hmac.new(_secret(), payload.encode("utf-8"), hashlib.sha256).digest()
    ).decode("ascii").rstrip("=")


def make_token(email: str) -> str:
    """Кука: адрес, время выдачи, метка пароля и подпись.

    Без подписи адрес подделывается, без метки пароля — украденная кука
    живёт до истечения срока даже после смены пароля.
    """
    import store

    email = normalize_email(email)
    with store.connect() as conn:
        row = conn.execute("SELECT password FROM users WHERE email = ?", (email,)).fetchone()
    tag = _pwd_tag(row["password"] if row else "")
    issued = int(time.time())
    payload = f"{email}|{issued}|{tag}"
    raw = f"{payload}|{_sign(payload)}"
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


def read_token(token: str) -> str:
    """Адрес из куки или пустая строка. Проверяет подпись, срок и пароль."""
    import store

    if not token:
        return ""
    try:
        padded = token + "=" * (-len(token) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
        email, issued, tag, signature = raw.rsplit("|", 3)
        issued_at = int(issued)
    except (ValueError, UnicodeDecodeError, base64.binascii.Error):
        return ""
    if not hmac.compare_digest(signature, _sign(f"{email}|{issued}|{tag}")):
        return ""
    if time.time() - issued_at > SESSION_TTL:
        return ""
    # Пользователь мог быть удалён, а пароль — сменён. Обе проверки здесь,
    # а не только при входе: иначе отзыв доступа не работает.
    with store.connect() as conn:
        row = conn.execute("SELECT password FROM users WHERE email = ?", (email,)).fetchone()
    if row is None or not hmac.compare_digest(tag, _pwd_tag(row["password"])):
        return ""
    return email


def check_credentials(email: str, password: str) -> str:
    """Проверить пару и вернуть адрес при успехе. Пусто — не пускать."""
    import store

    email = normalize_email(email)
    if not email or not password:
        return ""
    with store.connect() as conn:
        row = conn.execute(
            "SELECT password FROM users WHERE email = ?", (email,)
        ).fetchone()
    if row is None:
        # Сверяем с пустым хешем: одинаковое время ответа на «нет такого» и
        # «неверный пароль», иначе перебором собирается список адресов.
        verify_password(password, hash_password("—"))
        return ""
    if not verify_password(password, row["password"]):
        return ""
    with store.connect() as conn:
        conn.execute(
            "UPDATE users SET last_login_at = datetime('now') WHERE email = ?", (email,)
        )
    return email


def login_allowed(email: str) -> tuple[bool, int]:
    """Не заблокирован ли вход по этому адресу. Возвращает (можно, сколько ждать)."""
    now = time.time()
    marks = [t for t in _FAILS.get(normalize_email(email), []) if now - t < FAIL_WINDOW]
    _FAILS[normalize_email(email)] = marks
    if len(marks) >= FAIL_LIMIT:
        return False, int(FAIL_WINDOW - (now - marks[0])) + 1
    return True, 0


def note_fail(email: str) -> None:
    key = normalize_email(email)
    _FAILS.setdefault(key, []).append(time.time())


def clear_fails(email: str) -> None:
    _FAILS.pop(normalize_email(email), None)
