@echo off
rem My Tablet Server for Windows. Run it from anywhere: windows\tablet install
setlocal
set "HERE=%~dp0"
set "APP=%HERE%..\pc-core\tablet.py"
if exist "%HERE%python\python.exe" (
  "%HERE%python\python.exe" "%APP%" %*
) else (
  where py >NUL 2>NUL
  if not errorlevel 1 (
    py -3 "%APP%" %*
  ) else (
    python "%APP%" %*
  )
)
exit /b %errorlevel%
