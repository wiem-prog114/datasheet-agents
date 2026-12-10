@echo off
cd /d "%~dp0"
title DatasheetAgents - Installation

py -3.12 --version >nul 2>&1
if errorlevel 1 (
    echo Python 3.12 est requis.
    start "" https://www.python.org/downloads/
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    py -3.12 -m venv .venv
    if errorlevel 1 goto erreur
)

".venv\Scripts\python.exe" -m pip install -e .
if errorlevel 1 goto erreur

echo Installation terminee.
pause
exit /b 0

:erreur
echo Echec de l'installation. Verifiez votre connexion Internet.
pause
exit /b 1
