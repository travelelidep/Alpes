@echo off
title Alpez Caja
cd /d "%~dp0"
if not exist alpez_caja.config.json (
  echo Falta alpez_caja.config.json
  echo Copia alpez_caja_config.ejemplo.json con ese nombre y completa el token.
  pause
  exit /b 1
)
python alpez_caja_agente.py --config alpez_caja.config.json
if errorlevel 1 (
  echo.
  echo Si falta Python, instala Python 3.10 o superior desde python.org
  echo y vuelve a ejecutar este archivo. O usa AlpezCaja.exe.
  pause
)
