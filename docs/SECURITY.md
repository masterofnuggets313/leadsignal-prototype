# Безопасность LeadSignal — аудит 18.12.2026

## Что проверено и исправлено

| Область | Состояние | Где |
|---|---|---|
| SSRF при поиске сайта | `sitesearch._fetch_text` ходит только через `netguard.safe_get` (проверка каждого редиректа, запрет приватных IP, схем кроме http/https) | `leadgen/sitesearch.py` |
| SSRF в headless-браузере | каждый запрос (документ, скрипт, XHR) проверяется `netguard.check_url` до выполнения через route-хендлер; `data:`/`blob:` пропускаются | `leadgen/browser.py` |
| Внутренние адреса | `netguard.check_url`: localhost, `.local`, private/loopback/link-local/reserved/multicast, учётные данные в URL | `leadgen/netguard.py` |
| Аутентификация | PBKDF2 (200k итераций), подписанная кука (HMAC), `httponly`, `samesite=lax`, `secure` на https, лимит 8 попыток за 15 минут | `webapp/auth.py`, `webapp/app.py` |
| Изоляция данных | `runs.owner`, `imports.owner`; видимость: свои + без владельца (наследие); проверка в `/api/runs`, `/api/runs/latest`, `/api/runs/{id}`, `/leads`, `/jobs`, `/cancel`, `/api/leads/{id}`, `/api/export*`, `/api/import/history`, `/api/import/report/{id}` | `webapp/store.py`, `webapp/app.py` |
| Загрузка файлов | лимит 2 МБ, только `.csv`/`.xlsx`, декодирование utf-8/cp1251, XLSX через `openpyxl(read_only=True, data_only=True)`, нормализация и проверки значений | `leadgen/importer.py`, `webapp/app.py` |
| SQL-инъекции | все запросы параметризованы (`?`), динамические части — только имена колонок из кода | `webapp/store.py` |
| XSS | вывод в интерфейсе экранируется `esc()` | `webapp/static/app.js` |
| Секреты | `.env`, `*.local.json`, `session.key`, `*.session`, `*.sqlite3*`, `*.bak*`, `data/tenders*.json`, `data/uploads/` — в `.gitignore`; ключи не пишутся в логи | `.gitignore` |
| ПДн в репозитории | история вычищена `git-filter-repo` (бэкап базы, извещения с контактными лицами) | — |

## Что осталось (честно)

- **DNS rebinding** не закрыт полностью: между проверкой и соединением `requests` резолвит имя ещё раз. Снижено проверкой на каждом хопе; полностью лечится egress-прокси или сетевым namespace.
- **CSRF-токены** не используются: защита на `SameSite=Lax` + `httponly`-куке. Для внутреннего пилота приемлемо, для внешнего SaaS стоит добавить.
- **Аудит действий пользователей** реализован: таблица `audit_log` и `GET /api/audit` (запуск/отмена прогона, просмотр лида, выгрузки, импорт).
- **Резервные копии**: делаются вручную/на сервере, автоматического шифрованного бэкапа нет.
- Платные источники (DaData «Подбор персоналии», Контур, VK API) не подключены — статусы `needs_key` в реестре источников.
