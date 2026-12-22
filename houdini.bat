@echo off
setlocal EnableExtensions DisableDelayedExpansion

REM Both the generated template and the editable path list are UTF-8.
set "HV_PREVIOUS_CP="
for /f "tokens=2 delims=:" %%C in ('"%SystemRoot%\System32\chcp.com"') do set "HV_PREVIOUS_CP=%%C"
"%SystemRoot%\System32\chcp.com" 65001 >nul

set "HOUDINI_EXE=@HOUDINI_EXE@"
set "HOUDINI_USER_PREF_DIR=@HOUDINI_USER_PREF_DIR@"
set "HVENVLOADER_LAUNCHER=1"
set "HVENVLOADER_LAUNCHER_PATH=%~f0"
set "HVENVLOADER_BASE_PYTHONPATH=%PYTHONPATH%"
set "HVENVLOADER_BASE_PATH=%PATH%"
set "HVENVLOADER=@HVENVLOADER@"
set "SCRIPT_DIR=%~dp0"
set "PYTHON_SITE_PACKAGES=%SCRIPT_DIR%.venv\Lib\site-packages"
set "HVENVLOADER_PROJECT_PACKAGE_DIR=%SCRIPT_DIR%packages"
set "HVENVLOADER_EDITABLE_PACKAGE_DIR=%SCRIPT_DIR%.hvenvloader\editable_packages"
set "HVENVLOADER_PACKAGE_SYNC=%HVENVLOADER%\scripts\python\hvenvloader\package_sync.py"
set "HVENVLOADER_PYTHON_PATHS=%PYTHON_SITE_PACKAGES%\_hvenvloader_python_paths.txt"
set "VENV_PYTHON=%SCRIPT_DIR%.venv\Scripts\python.exe"

if not exist "%VENV_PYTHON%" (
    echo hvenvloader: missing "%VENV_PYTHON%". Run uv sync first. >&2
    goto :sync_failed
)
"%VENV_PYTHON%" -I -S "%HVENVLOADER_PACKAGE_SYNC%" "%PYTHON_SITE_PACKAGES%" "%HVENVLOADER_EDITABLE_PACKAGE_DIR%"
if errorlevel 1 goto :sync_failed

set "HOUDINI_PACKAGE_DIR=%PYTHON_SITE_PACKAGES%"
if exist "%HVENVLOADER_PROJECT_PACKAGE_DIR%\" set "HOUDINI_PACKAGE_DIR=%HVENVLOADER_PROJECT_PACKAGE_DIR%;%HOUDINI_PACKAGE_DIR%"
if exist "%HVENVLOADER_EDITABLE_PACKAGE_DIR%\" set "HOUDINI_PACKAGE_DIR=%HOUDINI_PACKAGE_DIR%;%HVENVLOADER_EDITABLE_PACKAGE_DIR%"

set "HVENVLOADER_PYTHONPATH=%PYTHON_SITE_PACKAGES%"
if exist "%HVENVLOADER_PYTHON_PATHS%" (
    for /F "usebackq delims=" %%p in ("%HVENVLOADER_PYTHON_PATHS%") do (
        set "HV_NEXT_PATH=%%p"
        call :append_path
    )
    set "HV_NEXT_PATH="
)
if defined PYTHONPATH set "HVENVLOADER_PYTHONPATH=%HVENVLOADER_PYTHONPATH%;%PYTHONPATH%"
set "PYTHONPATH=%HVENVLOADER_PYTHONPATH%"
if defined HV_PREVIOUS_CP "%SystemRoot%\System32\chcp.com" %HV_PREVIOUS_CP% >nul
if defined HVENVLOADER_RESTART_HIP (
    "%HOUDINI_EXE%" %* "%HVENVLOADER_RESTART_HIP%"
) else (
    "%HOUDINI_EXE%" %*
)
exit /b %errorlevel%

:append_path
REM Avoid delayed expansion and never pass path text to CALL for reparsing.
set "HVENVLOADER_PYTHONPATH=%HVENVLOADER_PYTHONPATH%;%HV_NEXT_PATH%"
exit /b 0

:sync_failed
if defined HV_PREVIOUS_CP "%SystemRoot%\System32\chcp.com" %HV_PREVIOUS_CP% >nul
echo hvenvloader: environment setup failed. Houdini was not started. >&2
exit /b 1
