@echo off
setlocal
where py >nul 2>nul
if errorlevel 1 goto python
py -3.11 -B -X utf8 "%~dp0server.py" --open
if not errorlevel 1 exit /b 0
:python
python -B -X utf8 "%~dp0server.py" --open
if errorlevel 1 pause
