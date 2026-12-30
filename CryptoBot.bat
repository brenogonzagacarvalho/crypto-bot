@echo off
title AI-Trader Crypto Bot
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
powershell -ExecutionPolicy Bypass -File "%~dp0iniciar_bot.ps1"
pause
