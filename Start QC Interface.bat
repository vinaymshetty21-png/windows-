@echo off
title QC Interface
cd /d "%~dp0"
set PYCMD=
where py >nul 2>nul && set PYCMD=py -3
if "%PYCMD%"=="" where python >nul 2>nul && set PYCMD=python
if "%PYCMD%"=="" (
  echo Python 3.9+ is not installed.
  echo Download it from https://www.python.org/downloads/  ^(tick "Add python.exe to PATH"^)
  echo then double-click this file again.
  pause
  exit /b 1
)
%PYCMD% launcher.py %*
if errorlevel 1 pause
