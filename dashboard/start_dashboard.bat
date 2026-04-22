@echo off
title Market Maker Dashboard
echo Iniciando Market Maker Dashboard...
cd /d %~dp0
start cmd /k "cd /d %~dp0.. && python -m uvicorn dashboard.backend.main:app --host 0.0.0.0 --port 8080 --reload"
timeout /t 3 >nul
start http://localhost:8080
echo.
echo Dashboard disponivel em: http://localhost:8080
echo Pressione qualquer tecla para fechar esta janela...
pause >nul
