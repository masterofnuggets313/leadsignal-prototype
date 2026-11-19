@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo.
echo   LeadSignal - прототип лидогенератора
echo   -----------------------------------
echo.

python -c "import fastapi, uvicorn" 2>nul
if errorlevel 1 (
    echo   Ставлю зависимости...
    python -m pip install -r requirements.txt
    echo.
)

if not exist "webapp\data.sqlite3" (
    echo   База пустая, собираю первый прогон. Это займёт пару минут.
    echo.
    python webapp\seed.py --min-strength weak --limit 16
    echo.
)

echo   Открываю http://127.0.0.1:8000
echo   Остановить: Ctrl+C
echo.
start "" http://127.0.0.1:8000
python webapp\app.py --port 8000
