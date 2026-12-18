@echo off
rem Hair Studio one-click installer. Optional: Install.cmd "D:\path\to\Vodka"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install.ps1" -Path "%~1"
