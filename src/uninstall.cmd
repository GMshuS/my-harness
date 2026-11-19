@echo off
rem zmcpz-harness shortcut: forward to zmcpz-harness.cmd with the uninstall operation.
call "%~dp0zmcpz-harness.cmd" uninstall %*
exit /b %ERRORLEVEL%
