@echo off
setlocal EnableExtensions

set "SELF=%~f0"

rem Se eleva igual que en install.cmd: cmd.exe y no este fichero, y una sola vez.
if "%~1"=="elevado" goto :admin
net session >nul 2>&1
if not errorlevel 1 goto :admin
echo Se necesitan permisos de administrador. Abriendo una ventana elevada...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -Verb RunAs -FilePath $env:COMSPEC -ArgumentList ('/c \"\"{0}\" elevado\"' -f $env:SELF)"
if not errorlevel 1 exit /b 0
echo No se ha podido abrir esa ventana.
pause
exit /b 1

:admin
echo Quitando la tarea programada y la regla de firewall de SimpleGroup Panel...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-windows.ps1" -Uninstall
set "RC=%ERRORLEVEL%"
echo.
echo panel.toml y la carpeta data\ se conservan.
pause
exit /b %RC%
