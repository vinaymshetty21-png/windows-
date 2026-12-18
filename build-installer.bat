@echo off
rem Builds dist\QC-Interface-Setup-<version>.exe  (needs Windows, Python 3.9+, Inno Setup 6)
cd /d "%~dp0"
where py >nul 2>nul || (echo Python is not installed - get it from python.org & pause & exit /b 1)
py -3 -m venv build-venv || goto :err
call build-venv\Scripts\activate.bat
python -m pip install -q -r requirements.txt pyinstaller || goto :err
pyinstaller QCInterface.spec --noconfirm --clean || goto :err
set "ISCC="
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if not defined ISCC (
  echo Inno Setup 6 is not installed. Get it from https://jrsoftware.org/isdl.php and run this again.
  echo The program itself is already built in dist\QCInterface\
  pause & exit /b 1
)
"%ISCC%" installer\QCInterface.iss || goto :err
echo.
echo Done:  dist\QC-Interface-Setup-*.exe
pause & exit /b 0
:err
echo Build failed - see the messages above.
pause & exit /b 1
