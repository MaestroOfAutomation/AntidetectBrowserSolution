@echo off
::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::
::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::
::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::::
rem Windows: creates venv, installs dependencies, opens the GUI. Arguments go to main.py (e.g. run.bat list).
rem run.bat of 1.x runs git pull and then reads this file on from its own byte 108 (116 with CRLF):
rem that read lands on the colon lines above.
cd /d "%~dp0"

rem cmd reads on from the byte where it stopped, in the copy of this file that git pull wrote.
if "%ANTIDETECT_PULLED%"=="1" (
    set "ANTIDETECT_PULLED="
) else if exist .git if not "%NO_UPDATE%"=="1" (
    git pull --ff-only || echo git pull skipped: local changes or no network
    set "ANTIDETECT_PULLED=1"
    "%~f0" %*
)

set "IS_NEW_ENOUGH=import sys; sys.exit(sys.version_info < (3, 11))"
set "VENV_PROBLEM="
rem 1.x marked its venv with Lib\site-packages\installed: its playwright 1.50 needs pyee 12, patchright 13+.
if exist venv\Lib\site-packages\installed set "VENV_PROBLEM=The venv is from 1.x"
rem 1.x asked for Python 3.10: nicegui 4 needs 3.11.
if exist venv if not defined VENV_PROBLEM (
    venv\Scripts\python.exe -c "%IS_NEW_ENOUGH%" >nul 2>&1
    if errorlevel 1 set "VENV_PROBLEM=The venv has Python older than 3.11"
)

rem run.bat of 1.x activated the venv: python is the one that goes away with it, the next may be older.
if defined VENV_PROBLEM if exist venv\Scripts\deactivate.bat call venv\Scripts\deactivate.bat

set "NEED_VENV="
if not exist venv set "NEED_VENV=1"
if defined VENV_PROBLEM set "NEED_VENV=1"
set "PYTHON_COMMAND="
if defined NEED_VENV (
    for %%P in ("python" "py -3" "py -3.15" "py -3.14" "py -3.13" "py -3.12" "py -3.11") do (
        if not defined PYTHON_COMMAND (
            %%~P -c "%IS_NEW_ENOUGH%" >nul 2>&1 && set "PYTHON_COMMAND=%%~P"
        )
    )
)
if defined NEED_VENV if not defined PYTHON_COMMAND (
    echo Python 3.11 or newer is needed: https://www.python.org/downloads/
    pause
    exit /b 1
)
if defined VENV_PROBLEM (
    echo %VENV_PROBLEM%: creating it again...
    rmdir /s /q venv
)
if defined NEED_VENV (
    echo Creating virtual environment...
    %PYTHON_COMMAND% -m venv venv
)
call venv\Scripts\activate

echo Installing dependencies...
python -m pip install --quiet --upgrade pip
python -m pip install --quiet -r requirements.txt

python main.py browsers | findstr /r /b /c:"chrome  *ready" >nul
if errorlevel 1 (
    echo Google Chrome not found: installing Chromium for the chromium browser...
    python -m patchright install --no-shell chromium
)

python main.py %*
pause
