@echo off
rem claude-teleop 进程守护：崩溃或被看门狗击杀后 5 秒自动拉起
:loop
cd /d "%~dp0"
venv\Scripts\python.exe bot.py >nul 2>>bot_stderr.log
timeout /t 5 /nobreak >nul
goto loop
