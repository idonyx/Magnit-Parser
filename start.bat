@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Magnit Discount Parser

if not exist ".env" (
  echo Не найден файл .env. Скопируй .env.example в .env и заполни TELEGRAM_BOT_TOKEN.
  pause
  exit /b 1
)

echo Запускаю помощника по скидкам Магнита...
echo Сайт откроется на http://127.0.0.1:8765
python main.py
echo.
echo Бот остановлен. Если это произошло неожиданно — смотри data\app.log.
pause >nul
