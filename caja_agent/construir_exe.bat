@echo off
rem Construye AlpezCaja.exe (un solo archivo, sin instalador) en la carpeta dist.
rem Requiere conexion a internet la primera vez: pip install pyinstaller
cd /d "%~dp0"
python -m pip install --upgrade pyinstaller || goto :error
python -m PyInstaller --onefile --name AlpezCaja --add-data "alpez_marcas_fiscales.json;." --collect-submodules alpez_caja_fuentes alpez_caja_agente.py || goto :error
echo.
echo Listo: dist\AlpezCaja.exe
echo Copia junto al exe: alpez_caja.config.json
goto :eof
:error
echo Fallo la construccion.
exit /b 1
