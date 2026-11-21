@echo off
rem zmcpz-harness CMD entry: locate the .venv interpreter, forward to scripts\harness.py.
rem Resolution order: <home>\.zmcpz-harness\.venv\Scripts\python.exe (3.11+ with
rem yaml/jsonschema; a half-broken venv falls through to bootstrap) -> py -3 / python +
rem bootstrap.py. System interpreters only bootstrap, so their probe checks the version.
rem ASCII only on purpose: a BOM-less UTF-8 batch file would be garbled in a GBK console.
setlocal EnableExtensions
set "SELF_DIR=%~dp0"
set "SCRIPTS_DIR=%SELF_DIR%scripts"
set "HARNESS_PY=%SCRIPTS_DIR%\harness.py"
set "BOOTSTRAP_PY=%SCRIPTS_DIR%\bootstrap.py"
set "VERSION_PROBE=import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
set "RUNTIME_PROBE=import sys, yaml, jsonschema; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
set "PYCMD="
set "PYARG="
set "TARGET_PY=%HARNESS_PY%"

if not exist "%HARNESS_PY%" (
    echo zmcpz-harness: missing internal script %HARNESS_PY%, re-fetch the release package. 1>&2
    exit /b 1
)
if not exist "%BOOTSTRAP_PY%" (
    echo zmcpz-harness: missing bootstrap script %BOOTSTRAP_PY%, re-fetch the release package. 1>&2
    exit /b 1
)

set "HOME_ROOT=%ZMCPZ_HARNESS_HOME%"
if not defined HOME_ROOT set "HOME_ROOT=%USERPROFILE%"
set "BASE_DIR=%HOME_ROOT%\.zmcpz-harness"
set "VENV_PY=%BASE_DIR%\.venv\Scripts\python.exe"

if exist "%VENV_PY%" (
    "%VENV_PY%" -c "%RUNTIME_PROBE%" >nul 2>nul
    if not errorlevel 1 (
        set "PYCMD=%VENV_PY%"
        set "PYARG="
    )
)
if defined PYCMD goto :run

set "TARGET_PY=%BOOTSTRAP_PY%"
call :probe py -3
if defined PYCMD goto :run
call :probe python
if defined PYCMD goto :run

echo zmcpz-harness: no Python 3.11+ found; install one and run install to bootstrap. 1>&2
exit /b 1

:run
if defined PYARG (
    "%PYCMD%" %PYARG% -X utf8 "%TARGET_PY%" %*
) else (
    "%PYCMD%" -X utf8 "%TARGET_PY%" %*
)
exit /b %ERRORLEVEL%

:probe
if defined PYCMD goto :eof
%1 %2 -c "%VERSION_PROBE%" >nul 2>nul
if errorlevel 1 goto :eof
set "PYCMD=%1"
set "PYARG=%2"
goto :eof
