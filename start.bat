@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo.
echo   LeadSignal - прототип лидогенератора
echo   -----------------------------------
echo.

set PY=python

if exist ".venv\Scripts\python.exe" goto have_venv

REM Проверяем весь набор модулей, которые нужны на старте, а не только
REM fastapi: yaml импортируется в pipeline.py, и раньше запуск падал уже
REM после того, как проверка зависимостей прошла успешно.
python -c "import yaml, bs4, dns, requests, fastapi, uvicorn" 2>nul
if not errorlevel 1 goto system_ok

echo   Готовлю окружение, это займет минуту...
python -m venv .venv
if errorlevel 1 goto no_python
set PY=.venv\Scripts\python.exe
"%PY%" -m pip install --quiet --upgrade pip
"%PY%" -m pip install --quiet -r requirements.txt
if errorlevel 1 goto deps_failed
goto ready

:system_ok
echo   Зависимости на месте, запускаю системным python.
goto ready

:have_venv
echo   Запускаю из окружения .venv.
goto ready

:no_python
echo.
echo   Python не найден в PATH. Поставьте Python 3.12 или новее и запустите снова.
echo   Скачать: https://www.python.org/downloads/
pause
exit /b 1

:deps_failed
echo.
echo   Не удалось поставить зависимости. Проверьте интернет и requirements.txt.
pause
exit /b 1

:ready
if not exist "webapp\data.sqlite3" (
    echo   База пустая, собираю первый прогон. Это займет пару минут.
    "%PY%" webapp\seed.py --min-strength weak --limit 16
)

echo   Открываю http://127.0.0.1:8000
echo   Остановить: Ctrl+C
echo.
start "" http://127.0.0.1:8000
"%PY%" webapp\app.py --port 8000
