@echo off
rem Respaldo de la base de datos del sistema en un archivo con fecha, dentro de C:\Respaldos (fuera de la carpeta del proyecto).
rem Solo LEE la base: no modifica nada. El archivo tiene datos personales y firmas: guardarlo en un lugar seguro.
setlocal
cd /d "%~dp0.."
if not exist C:\Respaldos mkdir C:\Respaldos
echo.
echo Pega la "External Database URL" de la base (la copias de Render: la base, pestaña Connect) y toca Enter.
set /p URL="URL: "
if "%URL%"=="" (echo No pegaste nada. & pause & exit /b 1)
for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd_HH-mm"') do set FECHA=%%d
call .venv\Scripts\activate
python scripts\copiar_base.py respaldar "%URL%" "C:\Respaldos\respaldo-%FECHA%.zip"
if errorlevel 1 (echo. & echo NO SE PUDO HACER EL RESPALDO. Mira el mensaje de arriba. & pause & exit /b 1)
echo.
echo Listo: C:\Respaldos\respaldo-%FECHA%.zip
pause
