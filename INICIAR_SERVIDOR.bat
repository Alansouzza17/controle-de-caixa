@echo off
setlocal
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
    echo Ambiente Python nao encontrado. Execute INICIAR_WINDOWS.bat primeiro.
    pause
    exit /b 1
)
.venv\Scripts\python.exe -c "import sys; raise SystemExit(0 if sys.version_info[:2] in ((3, 13), (3, 15)) else 1)"
if errorlevel 1 (
    echo Versao Python incorreta no ambiente virtual. Execute INICIAR_WINDOWS.bat para recria-lo com Python 3.13 ou 3.15.
    pause
    exit /b 1
)
.venv\Scripts\python.exe -m uvicorn app:app --host 0.0.0.0 --port 8000
pause
