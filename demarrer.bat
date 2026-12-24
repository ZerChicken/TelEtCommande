@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
cd /d "%~dp0"
title Agent TelEtCommande

rem Un seul geste pour mettre à jour, vérifier et lancer. L'argument /verif
rem s'arrête juste avant le lancement : utile pour contrôler sans rien démarrer.
set VERIF=0
if /i "%~1"=="/verif" set VERIF=1

echo ========================================
echo   Agent TelEtCommande
echo ========================================
echo.

rem --- 1. Mise à jour du dépôt ---------------------------------------------
where git >nul 2>&1
if errorlevel 1 (
    echo [ATTENTION] git introuvable : mise a jour ignoree.
) else (
    for /f "delims=" %%m in ('git status --porcelain 2^>nul') do set MODIFS=1
    if defined MODIFS (
        echo [ATTENTION] Des fichiers sont modifies ici : "git pull" est ignore
        echo       pour ne rien ecraser de votre travail.
    ) else (
        echo [1/6] Mise a jour du depot...
        git pull --ff-only
        if errorlevel 1 echo       [ATTENTION] Echec du pull : on continue avec la version locale.
    )
)
echo.

rem --- 2. Python -----------------------------------------------------------
where python >nul 2>&1
if errorlevel 1 (
    echo [ X ] Python introuvable. Installez-le depuis python.org, en cochant
    echo       "Add python.exe to PATH".
    goto :fin_erreur
)
for /f "delims=" %%v in ('python --version 2^>^&1') do echo [2/6] %%v
echo.

rem --- 3. Bibliotheques ----------------------------------------------------
echo [3/6] Verification des bibliotheques...
for /f "delims=" %%m in ('python -c "import importlib.util as u; print(' '.join(n for n in ['flask','waitress','pyautogui','websockets','aiohttp','aiortc','comtypes'] if u.find_spec(n) is None))"') do set MANQUE=%%m
if "!MANQUE!"=="" (
    echo       Toutes presentes.
) else (
    echo       Manquantes :!MANQUE!
    echo       Installation...
    python -m pip install -r requirements.txt --disable-pip-version-check
    if errorlevel 1 (
        echo [ X ] L'installation a echoue. Lisez l'erreur ci-dessus.
        goto :fin_erreur
    )
)
echo.

rem --- 4. Jeton de jumelage ------------------------------------------------
echo [4/6] Jeton de jumelage...
if not exist config.json (
    echo       Absent : il sera cree au demarrage. Le canal direct restera
    echo       inactif tant que vous n'y aurez pas colle de jeton.
) else (
    for /f "delims=" %%j in ('python -c "import json;print('oui' if (json.load(open('config.json',encoding='utf-8')).get('jeton') or '').strip() else 'non')" 2^>nul') do set JETON=%%j
    if "!JETON!"=="oui" (echo       Present.) else (echo       [ATTENTION] config.json ne contient aucun jeton : menu de la telecommande ^> Reglages ^> Jumeler.)
)
echo.

rem --- 5. Brave et l'arbre d'accessibilite ---------------------------------
echo [5/6] Navigateur...
for /f "delims=" %%b in ('powershell -NoProfile -Command "$p = Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'brave.exe' -or $_.Name -eq 'chrome.exe' }; if (-not $p) { 'ABSENT' } elseif (($p.CommandLine -join ' ') -match 'force-renderer-accessibility') { 'AVEC' } else { 'SANS' }" 2^>nul') do set BRAVE=%%b
if "!BRAVE!"=="AVEC"   echo       Pret : l'aimant verra aussi les boutons des pages web.
rem Navigateur ferme : rien a signaler. L'agent fonctionne, l'aimant aussi sur
rem les fenetres ordinaires, et il n'y a aucun conflit possible. Le dire
rem revenait a inquieter sans motif.
if "!BRAVE!"=="ABSENT" echo       Ferme. Rien a faire.
if "!BRAVE!"=="SANS" (
    rem Renvoyer vers un autre script etait une corvee inutile : les deux
    rem fichiers restent separes, parce que relancer le navigateur ferme vos
    rem onglets et n'a pas a se produire a chaque demarrage de l'agent. Mais
    rem quand le cas se presente, autant le proposer ici.
    echo       Ouvert, mais l'aimant ne verra pas les boutons des pages web.
    echo       ^(il fonctionnera sur les fenetres ordinaires^)
    echo.
    set REPBRAVE=
    set /p REPBRAVE=      Relancer Brave pour y remedier ? Vos onglets reviendront. [O/n] 
    if /i "!REPBRAVE!"=="O" (
        call "%~dp0brave-aimant.bat"
    ) else (
        echo       Tres bien, on continue sans.
    )
)
echo.

rem --- 6. Un seul agent a la fois -----------------------------------------
rem Deux agents partageant le meme jeton repondent tous deux a chaque offre :
rem la page en retient une au hasard, les ports se disputent, et la
rem telecommande affiche "Direct" pendant que le PC reste immobile. Le seul
rem indice etait une erreur 10048 noyee dans le journal.
echo [6/6] Agent deja en cours ?
set DEJA=
for /f "delims=" %%a in ('powershell -NoProfile -Command "$p = Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and $_.CommandLine -match 'main\.py' }; if ($p) { ($p | ForEach-Object { $_.ProcessId }) -join ' ' } else { '' }" 2^>nul') do set DEJA=%%a
if defined DEJA (
    echo       [ATTENTION] Un agent tourne deja ^(PID !DEJA!^).
    echo             Deux agents se disputent le meme jeton et les memes ports :
    echo             la telecommande dit "Direct" mais le PC ne bouge pas.
    echo.
    rem Entree valait abandon, ce qui prenait l'utilisateur a contre-pied :
    rem on ne lance ce script que pour demarrer. Il faut desormais refuser
    rem explicitement.
    set REPONSE=
    set /p REPONSE=      Arreter l'autre et continuer ? [O/n] 
    if /i "!REPONSE!"=="N" (
        echo.
        echo       ABANDON : l'ancien agent reste en place, rien n'a ete lance.
        goto :fin
    )
    for %%i in (!DEJA!) do taskkill /pid %%i >nul 2>&1
    echo       Ancien agent arrete.
    timeout /t 2 /nobreak >nul
) else (
    echo       Non, la voie est libre.
)
echo.

if "%VERIF%"=="1" (
    echo Verification terminee ^(/verif^) : rien n'a ete lance.
    goto :fin
)

echo ========================================
echo   Demarrage. Ctrl+C pour arreter.
echo ========================================
echo.
python main.py
echo.
echo L'agent s'est arrete.

:fin
echo.
pause
exit /b 0

:fin_erreur
echo.
pause
exit /b 1
