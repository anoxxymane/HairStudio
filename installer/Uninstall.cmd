@echo off
rem Removes HairStudioAddon.asi. Optional: Uninstall.cmd "D:\path\to\Vodka"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install.ps1" -Uninstall -Path "%~1"
