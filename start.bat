@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Запуск сервера "Философия религии: Совет и Софисты (Мафия)"...
start "" "http://localhost:8080/admin"
python server.py
pause
