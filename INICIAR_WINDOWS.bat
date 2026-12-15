@echo off
setlocal
cd /d "%~dp0"
set "PYTHON_EXE=%LOCALAPPDATA%\Python\pythoncore-3.15-64\python.exe"
if not exist "%PYTHON_EXE%" set "PYTHON_EXE=%LOCALAPPDATA%\Python\pythoncore-3.13-64\python.exe"
if not exist "%PYTHON_EXE%" (
    echo Erro: nao encontrei Python 3.15 nem 3.13 em "%LOCALAPPDATA%\Python\".
    echo Ajuste PYTHON_EXE neste arquivo para o caminho do Python instalado.
    pause
    exit /b 1
)

"%PYTHON_EXE%" -c "import sys; assert sys.version_info[:2] in ((3, 13), (3, 15))"
if errorlevel 1 goto erro_versao_python

if exist .venv rmdir /s /q .venv
if exist .venv goto erro_remocao_venv
"%PYTHON_EXE%" -m venv .venv
if errorlevel 1 goto erro_venv
if not exist .venv\Scripts\python.exe goto erro_venv

.venv\Scripts\python.exe -m pip install --upgrade pip
if errorlevel 1 goto erro_pip
.venv\Scripts\python.exe -m pip install -r requirements.txt
if errorlevel 1 goto erro_deps

echo.
echo Instalacao concluida. Para iniciar novamente, execute INICIAR_SERVIDOR.bat
pause
exit /b 0

:erro_venv
echo Erro ao criar o ambiente virtual.
pause
exit /b 1

:erro_versao_python
echo O executavel encontrado nao e Python 3.13 ou 3.15. Ajuste PYTHON_EXE para o Python instalado.
pause
exit /b 1

:erro_remocao_venv
echo Nao foi possivel substituir a pasta .venv. Feche programas que estejam usando esse ambiente e tente novamente.
pause
exit /b 1

:erro_pip
echo Erro ao atualizar o pip.
pause
exit /b 1

:erro_deps
echo Erro ao instalar as dependencias.
pause
exit /b 1
