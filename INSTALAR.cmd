@echo off
chcp 65001 >nul
title Programas de Que Se Vea
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0instalar.ps1"
pause
