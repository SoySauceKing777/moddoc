@echo off
rem Take a tier-C market snapshot into outputs\market-feed-<date>\ and show it.
rem Double-click, or: samples\run_market_feed.bat [YYYY-MM-DD]
setlocal
cd /d "%~dp0.."
if exist .venv\Scripts\python.exe (set PY=.venv\Scripts\python.exe) else (set PY=python)
if "%~1"=="" (for /f %%d in ('%PY% -c "import datetime;print(datetime.date.today().isoformat())"') do set VD=%%d) else (set VD=%~1)
set OUT=outputs\market-feed-%VD%
if not exist "%OUT%" mkdir "%OUT%"
echo Taking snapshot for valuation date %VD% into %OUT%
%PY% market_feed.py snapshot --valuation-date %VD% ^
    --fx USD/ZAR EUR/USD ^
    --equity NPN.JO AAPL ^
    --rates ZAR ^
    --iv AAPL:2027-03-19:230 ^
    --out "%OUT%\snapshot.json" --raw "%OUT%\raw.json"
echo.
echo Snapshot: %OUT%\snapshot.json   Raw responses: %OUT%\raw.json
echo If a line shows ERROR:, send raw.json back so the parser can be fixed.
pause
