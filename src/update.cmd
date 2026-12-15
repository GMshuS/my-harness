@echo off
rem my-harness shortcut: forward to my-harness.cmd with the update operation.
call "%~dp0my-harness.cmd" update %*
exit /b %ERRORLEVEL%
