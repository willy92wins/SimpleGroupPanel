@echo off
setlocal EnableExtensions

set "SELF=%~f0"
set "DAYZDIR=%~1"
set "PROFILEDIR=%~2"
set "MISSION=%~3"
if "%MISSION%"=="" set "MISSION=dayzOffline.chernarusplus"

rem Sin bloques entre parentesis: los cierra una ruta como C:\Program Files (x86)\...
rem "elevado" es de la ventana que abre este fichero: "net session" puede fallar tambien con permisos.
if "%~4"=="elevado" goto :admin
net session >nul 2>&1
if not errorlevel 1 goto :admin
echo Se necesitan permisos de administrador. Abriendo una ventana elevada...
rem Se eleva cmd.exe y no este fichero: si no, Windows pierde las carpetas por las comillas.
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -Verb RunAs -FilePath $env:COMSPEC -ArgumentList ('/c \"\"{0}\" \"{1}\" \"{2}\" \"{3}\" elevado\"' -f $env:SELF, $env:DAYZDIR, $env:PROFILEDIR, $env:MISSION)"
if not errorlevel 1 exit /b 0
echo No se ha podido abrir esa ventana.
pause
exit /b 1

:admin
rem Con el panel ya instalado no se pregunta nada: se actualiza y panel.toml queda como esta.
if not defined DAYZDIR if exist "C:\SGPanel\panel.toml" goto :update

if not defined DAYZDIR set /p "DAYZDIR=Carpeta del servidor DayZ (ej. C:\DayZServer): "
if not defined PROFILEDIR set /p "PROFILEDIR=Carpeta de perfiles de DayZ (la de -profiles=): "
rem Fuera las comillas de "Copiar como ruta de acceso" y la barra final: parten la orden de abajo.
if defined DAYZDIR set "DAYZDIR=%DAYZDIR:"=%"
if defined PROFILEDIR set "PROFILEDIR=%PROFILEDIR:"=%"
if not defined DAYZDIR goto :missing
if not defined PROFILEDIR goto :missing
if "%DAYZDIR:~-1%"=="\" set "DAYZDIR=%DAYZDIR:~0,-1%"
if "%PROFILEDIR:~-1%"=="\" set "PROFILEDIR=%PROFILEDIR:~0,-1%"

echo Instalando SimpleGroup Panel...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-windows.ps1" -DayZDir "%DAYZDIR%" -ProfileDir "%PROFILEDIR%" -Mission "%MISSION%"
goto :done

:update
echo Actualizando SimpleGroup Panel...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-windows.ps1"

:done
set "RC=%ERRORLEVEL%"
echo.
if not "%RC%"=="0" echo El instalador termino con errores (codigo %RC%).
pause
exit /b %RC%

:missing
echo Faltan la carpeta del servidor DayZ o la de perfiles.
pause
exit /b 1
