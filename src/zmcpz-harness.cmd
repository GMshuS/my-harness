@echo off
rem zmcpz-harness CMD entry: locate Python and forward to scripts\harness.py. No business logic.
rem Resolution order: python from runtime.local.json -> fixed candidates (py -3, python, 3.11+).
rem Everything is ASCII on purpose: a BOM-less UTF-8 batch file would be garbled in a GBK console.
setlocal EnableExtensions
set "SELF_DIR=%~dp0"
set "HARNESS_PY=%SELF_DIR%scripts\harness.py"
set "RUNTIME_FILE=%SELF_DIR%runtime.local.json"
set "PROBE=import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
set "PYCMD="
set "PYARG="

if not exist "%HARNESS_PY%" (
    echo zmcpz-harness: missing internal script %HARNESS_PY%, re-fetch the release package. 1>&2
    exit /b 1
)

if exist "%RUNTIME_FILE%" call :read_runtime
if defined PYCMD goto :run

call :probe py -3
if defined PYCMD goto :run
call :probe python
if defined PYCMD goto :run

echo zmcpz-harness: no Python 3.11+ found; install one or record its absolute path in runtime.local.json. 1>&2
exit /b 1

:run
if defined PYARG (
    "%PYCMD%" %PYARG% -X utf8 "%HARNESS_PY%" %*
) else (
    "%PYCMD%" -X utf8 "%HARNESS_PY%" %*
)
exit /b %ERRORLEVEL%

:read_runtime
rem No pipe inside the PowerShell one-liner: cmd would pass the caret as a literal argument.
for /f "usebackq delims=" %%A in (`powershell -NoProfile -Command "try{ $j = ConvertFrom-Json -InputObject (Get-Content -LiteralPath '%RUNTIME_FILE%' -Raw -Encoding UTF8); if($j.python){ Write-Output $j.python } }catch{ }"`) do set "PYCMD=%%A"
if not defined PYCMD goto :eof
if not exist "%PYCMD%" set "PYCMD="
if not defined PYCMD goto :eof
"%PYCMD%" -c "%PROBE%" >nul 2>nul
if errorlevel 1 set "PYCMD="
goto :eof

:probe
if defined PYCMD goto :eof
%1 %2 -c "%PROBE%" >nul 2>nul
if errorlevel 1 goto :eof
set "PYCMD=%1"
set "PYARG=%2"
goto :eof
