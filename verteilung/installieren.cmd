@echo off
rem Startet die Installation von "Mein Fernsehen" (ohne Administratorrechte).
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1"
if errorlevel 1 pause
