@echo off
setlocal
py -3.11 -B "%~dp0phone_gateway.py" --enable
if errorlevel 1 pause
