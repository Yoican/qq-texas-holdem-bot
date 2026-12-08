@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在启动 WSOP 德州扑克 QQ 机器人（OneBot v11）...
python bot.py
pause
