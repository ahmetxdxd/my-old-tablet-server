@echo off
rem Double-click this file to open My Tablet Server on Windows. Nothing is installed.
rem For an icon on the desktop and in the Start menu, run windows\install.cmd once.
call "%~dp0windows\tablet.cmd" ui
if errorlevel 1 pause
