@echo off
rem Adds My Tablet Server to the desktop and the Start menu. Then connect the tablet over USB and run: windows\tablet install
setlocal
where adb >NUL 2>NUL
if errorlevel 1 echo Note: adb is not installed yet. Get "SDK Platform-Tools" from developer.android.com and add it to PATH.
call "%~dp0tablet.cmd" shortcut
echo.
echo Done. Connect the tablet over USB (USB debugging on) and run:  windows\tablet install
pause
