# Builds the Windows release: dist\my-tablet-server-<version>-windows.zip
# It carries its own Python (the official embeddable build), so users do not need to install one.
# Third-party apps are never packed: the store downloads them.
$ErrorActionPreference = "Stop"
$PythonVersion = "3.13.9"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$Version = (Get-Content VERSION -Raw).Trim()
$Name = "my-tablet-server-$Version-windows"
$Stage = Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString())
$Dest = Join-Path $Stage $Name

try {
    New-Item -ItemType Directory -Force -Path "$Dest\android\store", "$Dest\extras", "dist" | Out-Null
    Copy-Item VERSION, LICENSE, README.md, THIRD_PARTY.md, start.cmd $Dest
    Copy-Item windows -Destination "$Dest\windows" -Recurse
    Remove-Item "$Dest\windows\package.ps1"
    Copy-Item pc-core -Destination "$Dest\pc-core" -Recurse
    Remove-Item "$Dest\pc-core\tests" -Recurse
    Copy-Item android\MyTabletServer.apk "$Dest\android\"
    Copy-Item android\server -Destination "$Dest\android\server" -Recurse
    Remove-Item "$Dest\android\server\tests" -Recurse
    Copy-Item android\store\catalog.json, android\store\runtime, android\store\hermes "$Dest\android\store\" -Recurse
    Copy-Item extras\screensavers -Destination "$Dest\extras\screensavers" -Recurse
    Get-ChildItem $Dest -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force

    $Embed = Join-Path $Stage "python.zip"
    Invoke-WebRequest "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-embed-amd64.zip" -OutFile $Embed
    Expand-Archive $Embed -DestinationPath "$Dest\windows\python"

    $Zip = Join-Path $Root "dist\$Name.zip"
    if (Test-Path $Zip) { Remove-Item $Zip }
    Compress-Archive -Path $Dest -DestinationPath $Zip
    Get-Item $Zip
} finally {
    Remove-Item $Stage -Recurse -Force -ErrorAction SilentlyContinue
}
