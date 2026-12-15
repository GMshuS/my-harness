@echo off
rem my-harness shortcut: forward to my-harness.cmd with the install operation.
call "%~dp0my-harness.cmd" install %*
exit /b %ERRORLEVEL%
