@echo off
rem my-harness shortcut: forward to my-harness.cmd with the uninstall operation.
call "%~dp0my-harness.cmd" uninstall %*
exit /b %ERRORLEVEL%
