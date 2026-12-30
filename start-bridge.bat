@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 启动 Agent Bridge 本地桥（127.0.0.1:8765）...
python bridge.py
pause