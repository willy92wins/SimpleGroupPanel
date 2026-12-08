@echo off
setlocal EnableExtensions

net session >nul 2>&1
if errorlevel 1 (
    echo Se necesitan permisos de administrador. Abriendo una ventana elevada...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b 0
)

echo Quitando la tarea programada y la regla de firewall de SimpleGroup Panel...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-windows.ps1" -Uninstall
set "RC=%ERRORLEVEL%"
echo.
echo panel.toml y la carpeta data\ se conservan.
pause
exit /b %RC%
