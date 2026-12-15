@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul

cd /d "%~dp0"
echo ============================================================
echo   Crawl_Ai - Cai dat moi truong Windows
echo ============================================================

if not exist "venv\Scripts\python.exe" (
    echo [1/4] Dang tao moi truong ao venv...
    where py >nul 2>&1
    if !errorlevel! equ 0 (
        py -3 -m venv venv
    ) else (
        python -m venv venv
    )
    if errorlevel 1 (
        echo [LOI] Khong tao duoc venv. Hay kiem tra da cai Python 3.11+ chua.
        exit /b 1
    )
) else (
    echo [1/4] Da co san venv, bo qua tao moi.
)

echo [2/4] Dang cap nhat pip va cai dat dependencies...
venv\Scripts\python.exe -m pip install --upgrade pip
if errorlevel 1 exit /b 1
venv\Scripts\python.exe -m pip install -r requirements.txt
if errorlevel 1 exit /b 1

echo [3/4] Dang cai dat Playwright Chromium...
venv\Scripts\python.exe -m playwright install chromium
if errorlevel 1 exit /b 1

echo [4/4] Dang kiem tra cu phap va unit test...
venv\Scripts\python.exe -m py_compile multi_worker.py multi_worker_control.py durable_crawler.py json_crawler.py crawl_images.py login_account.py
if errorlevel 1 exit /b 1
venv\Scripts\python.exe -m unittest tests.test_durable_crawler tests.test_multi_worker
if errorlevel 1 exit /b 1

echo.
echo ============================================================
echo   CAI DAT THANH CONG!
echo   Buoc tiep theo (dang nhap Google cho 2 worker):
echo     .\venv\Scripts\python.exe login_account.py --worker 1
echo     .\venv\Scripts\python.exe login_account.py --worker 2
echo   Sau do chay Multi-Worker:
echo     .\venv\Scripts\python.exe multi_worker.py --workers 2 --limit 1000
echo ============================================================
exit /b 0
