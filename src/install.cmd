@echo off
rem zmcpz-harness shortcut: forward to zmcpz-harness.cmd with the install operation.
call "%~dp0zmcpz-harness.cmd" install %*
exit /b %ERRORLEVEL%
