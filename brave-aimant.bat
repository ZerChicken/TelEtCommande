@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
title Brave avec accessibilite

rem Chromium ne construit l'arbre d'accessibilite de ses pages que s'il croit
rem parler a une aide technique. Le mode aimant en a besoin pour savoir ou sont
rem les boutons. Ce drapeau ne vaut qu'au demarrage du processus : ouvrir une
rem fenetre de plus dans un Brave deja lance ne sert a rien, il faut le fermer.

set NAVIGATEUR=
if exist "%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe" set NAVIGATEUR=%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe
if not defined NAVIGATEUR if exist "%ProgramFiles(x86)%\BraveSoftware\Brave-Browser\Application\brave.exe" set NAVIGATEUR=%ProgramFiles(x86)%\BraveSoftware\Brave-Browser\Application\brave.exe
if not defined NAVIGATEUR if exist "%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe" set NAVIGATEUR=%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe

if not defined NAVIGATEUR (
    echo [ X ] Brave introuvable aux emplacements habituels.
    echo       Modifiez ce script pour y mettre le chemin exact.
    pause
    exit /b 1
)

for /f "delims=" %%b in ('powershell -NoProfile -Command "$p = Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'brave.exe' }; if (-not $p) { 'ABSENT' } elseif (($p.CommandLine -join ' ') -match 'force-renderer-accessibility') { 'AVEC' } else { 'SANS' }" 2^>nul') do set ETAT=%%b

if "!ETAT!"=="AVEC" (
    echo Brave tourne deja avec l'accessibilite : j'ouvre simplement une fenetre.
    start "" "%NAVIGATEUR%" --new-window
    exit /b 0
)

if "!ETAT!"=="SANS" (
    echo Brave tourne, mais sans l'arbre d'accessibilite : le mode aimant ne
    echo verrait aucun element des pages.
    echo.
    echo Pour le corriger il faut fermer Brave entierement, puis le rouvrir.
    echo Vos onglets seront restaures a la reouverture.
    echo.
    set /p REPONSE=Fermer Brave et le relancer ? (O/N) :
    if /i not "!REPONSE!"=="O" (
        echo Annule. Rien n'a ete ferme.
        pause
        exit /b 0
    )
    echo Fermeture en douceur...
    taskkill /im brave.exe >nul 2>&1
    rem On laisse Brave enregistrer sa session avant d'insister
    timeout /t 4 /nobreak >nul
    tasklist /fi "imagename eq brave.exe" 2>nul | find /i "brave.exe" >nul
    if not errorlevel 1 (
        echo Certaines fenetres resistent, on insiste...
        taskkill /f /im brave.exe >nul 2>&1
        timeout /t 2 /nobreak >nul
    )
)

echo Lancement de Brave avec l'arbre d'accessibilite...
start "" "%NAVIGATEUR%" --force-renderer-accessibility
echo Fait. Le mode aimant peut desormais voir les elements des pages.
timeout /t 3 /nobreak >nul
exit /b 0
