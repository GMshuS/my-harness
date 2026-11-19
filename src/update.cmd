@echo off
rem zmcpz-harness shortcut: forward to zmcpz-harness.cmd with the update operation.
call "%~dp0zmcpz-harness.cmd" update %*
exit /b %ERRORLEVEL%
