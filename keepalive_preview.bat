@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"
title Huawei Preview - close this window to stop

if not defined PYTHON set "PYTHON=.venv\Scripts\python.exe"
if not defined SOURCES set "SOURCES=huawei-rtsp.txt"
if not defined MODEL set "MODEL=runs\detect\yolo26m_merged12_best_20261021_0957\weights\best.pt"
if not defined PORT set "PORT=8000"
if not defined DEVICE set "DEVICE=0"

:loop
"%PYTHON%" -X utf8 realtime_web.py --model "%MODEL%" --sources-file "%SOURCES%" --imgsz 960 --half --device %DEVICE% --port %PORT% --host 127.0.0.1
set "CODE=%errorlevel%"
echo.
echo [preview] exited with code %CODE%; restarting in 5 seconds. Close this window to stop.
timeout /t 5 /nobreak >nul
goto loop
