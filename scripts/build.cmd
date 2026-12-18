@echo off
rem Builds HairStudioAddon.asi (x64, MSVC). Output: dist\HairStudioAddon.asi
setlocal
set "VCVARS="
set "VSWHERE=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
if exist "%VSWHERE%" (
  for /f "usebackq tokens=*" %%i in (`"%VSWHERE%" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VCVARS=%%i\VC\Auxiliary\Build\vcvars64.bat"
)
if not defined VCVARS if exist "%ProgramFiles%\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars64.bat" set "VCVARS=%ProgramFiles%\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars64.bat"
if not defined VCVARS (
  echo Could not find Visual Studio C++ build tools ^(MSVC x64^). Install "Desktop development with C++".
  exit /b 1
)
call "%VCVARS%" >nul
if errorlevel 1 exit /b 1
cd /d "%~dp0..\src"
if not exist "..\dist" mkdir "..\dist"
cl /nologo /O2 /LD /EHsc /std:c++17 /MT HairStudioAddon.cpp /Fe:..\dist\HairStudioAddon.asi /Fo:..\dist\ /link /OPT:REF /OPT:ICF
if errorlevel 1 exit /b 1
del /q ..\dist\HairStudioAddon.obj ..\dist\HairStudioAddon.exp ..\dist\HairStudioAddon.lib 2>nul
echo Built dist\HairStudioAddon.asi
