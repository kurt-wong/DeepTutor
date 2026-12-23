@echo off
REM ============================================================================
REM RETIRED LAUNCHER - do not use.
REM
REM Owner decision (2026-12-13): AITutors keeps exactly two runtime entries.
REM
REM   daily use               Infrastructure\scripts\start-aitutors-lan.ps1
REM                           runtime home D:\Project\AITutors\DeepTutor
REM                           auth enabled, ports 18010 / 3782
REM
REM   automated verification  scripts\start-aitutors-runtime.ps1
REM                           runtime home ...\DeepTutor\data_e2e
REM                           auth off, ports 18010 / 3782
REM
REM This file used to start a backend on port 8001 against the same formal data
REM as the LAN entry. Two launchers serving one SQLite home is not a supported
REM topology (the application assumes a single writer process), so it is retired
REM instead of maintained. It refuses to start rather than leaving a second
REM writer possible.
REM
REM The SQLite temp-directory gate this file used to run still exists twice:
REM once inside the backend at startup (deeptutor.services.sqlite_runtime) and
REM once as the preflight of each supported launcher.
REM ============================================================================
echo.
echo This launcher is retired and will not start anything.
echo.
echo   daily use               Infrastructure\scripts\start-aitutors-lan.ps1
echo   automated verification  scripts\start-aitutors-runtime.ps1
echo.
exit /b 1
