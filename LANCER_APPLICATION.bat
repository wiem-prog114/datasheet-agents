@echo off
setlocal
cd /d "%~dp0"
title DatasheetAgents - ENISO

if not exist ".venv\Scripts\python.exe" (
    call INSTALLER.bat
    if errorlevel 1 exit /b 1
)

:menu
cls
echo ==========================================
echo          DATASHEET AGENTS - ENISO
echo       Wiem Boughattas - Amal Bouden
echo ==========================================
echo.
echo 1. Ouvrir le tableau de bord
echo 2. Extraction depuis un PDF
echo 3. Consulter les resultats SOLAX
echo 4. Consulter les resultats MCU
echo 5. Voir la video de demonstration
echo 6. Ouvrir la presentation
echo 7. Ouvrir le rapport
echo 8. Configurer les API
echo 9. Lancer un nouveau test SOLAX
echo 0. Quitter
echo.
set "choix="
set /p "choix=Votre choix : "
if "%choix%"=="0" exit /b
if "%choix%"=="1" goto dashboard
if "%choix%"=="2" goto extraction
if "%choix%"=="3" goto resultats
if "%choix%"=="4" goto mcu
if "%choix%"=="5" goto video
if "%choix%"=="6" goto presentation
if "%choix%"=="7" goto rapport
if "%choix%"=="8" goto config
if "%choix%"=="9" goto solax
echo Choix invalide.
pause
goto menu

:dashboard
start "Dashboard" ".venv\Scripts\python.exe" -m streamlit run ui/dashboard.py --server.port 8501
goto menu

:extraction
start "Extraction PDF" ".venv\Scripts\python.exe" -m streamlit run ui/app.py --server.port 8502
goto menu

:resultats
start "" "data\solax5\modele_onduleurs_rempli.xlsx"
goto menu

:mcu
start "" "data\final2_mcu30\results.xlsx"
goto menu

:video
start "" "data\livraison\Demo_SOLAX_voix_ElevenLabs.mp4"
goto menu

:presentation
start "" "data\livraison\DatasheetAgents_ENISO_final.html"
goto menu

:rapport
start "" "data\report\rapport_final.pdf"
goto menu

:config
if not exist .env copy .env.example .env
notepad .env
goto menu

:solax
cls
echo ==========================================
echo Nouveau traitement des 5 onduleurs SOLAX
echo ==========================================
echo Internet et cles API valides necessaires.
echo Les resultats existants seront conserves.
echo.
if not exist .env (
    echo Configurez d'abord les API avec l'option 8.
    pause
    goto menu
)
set LLM_PROVIDER=gemini
set LLM_MODEL=gemini-3.5-flash
set SEARCH_PROVIDER=tavily
set RUN_DIR=data\solax_test_%RANDOM%_%RANDOM%
echo Dossier de sortie : %RUN_DIR%
echo Traitement en cours. Ne fermez pas cette fenetre.
echo.
".venv\Scripts\python.exe" -m orchestrator.cli run --input data\test_onduleurs5.csv --input-config config\input_onduleurs.yaml --profile pv_inverter --data-dir "%RUN_DIR%" --downloader http --llm --max-attempts 5 --template data\modele_onduleurs.xlsx
if errorlevel 1 (
    echo Echec. Consultez les messages ci-dessus.
) else (
    echo Traitement termine. Consultez les statuts.
    start "" "%RUN_DIR%"
)
pause
goto menu
