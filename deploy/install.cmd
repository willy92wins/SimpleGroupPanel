@echo off
setlocal EnableExtensions

set "DAYZDIR=%~1"
set "PROFILEDIR=%~2"
set "MISSION=%~3"
if "%MISSION%"=="" set "MISSION=dayzOffline.chernarusplus"

if "%DAYZDIR%"=="" set /p "DAYZDIR=Carpeta del servidor DayZ (ej. C:\DayZServer): "
if "%PROFILEDIR%"=="" set /p "PROFILEDIR=Carpeta de perfiles de DayZ (la de -profiles=): "
if "%DAYZDIR%"=="" goto :missing
if "%PROFILEDIR%"=="" goto :missing

net session >nul 2>&1
if errorlevel 1 (
    echo Se necesitan permisos de administrador. Abriendo una ventana elevada...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -ArgumentList '\"%DAYZDIR%\"','\"%PROFILEDIR%\"','\"%MISSION%\"' -Verb RunAs"
    exit /b 0
)

echo Instalando SimpleGroup Panel...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-windows.ps1" -DayZDir "%DAYZDIR%" -ProfileDir "%PROFILEDIR%" -Mission "%MISSION%"
set "RC=%ERRORLEVEL%"
echo.
if not "%RC%"=="0" echo El instalador termino con errores (codigo %RC%).
pause
exit /b %RC%

:missing
echo Faltan la carpeta del servidor DayZ o la de perfiles.
pause
exit /b 1
