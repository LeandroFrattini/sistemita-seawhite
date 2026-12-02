@echo off
cd /d %~dp0
title Line-up Sea White (dejar esta ventana abierta)

if not exist .venv (
  echo Instalando por primera vez, esperar un minuto...
  rem el sistema se probo con Python 3.12: con una version mas nueva (3.13 / 3.14) algunas librerias no se instalan
  py -3.12 -m venv .venv 2>nul
  if errorlevel 1 py -3 -m venv .venv
  call .venv\Scripts\activate.bat
  python -m pip install --upgrade pip
  pip install -r requirements.txt
) else (
  call .venv\Scripts\activate.bat
)

echo.
echo ============================================================
echo   Line-up Sea White corriendo.
echo   Abrir en el navegador:  http://localhost:8010
echo   En otra PC de la red:   http://%COMPUTERNAME%:8010
echo   Para apagarlo: cerrar esta ventana.
echo ============================================================
echo.

start "" http://localhost:8010
python -m uvicorn app.main:app --host 0.0.0.0 --port 8010 --reload
