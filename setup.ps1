# One-line install for Windows (PowerShell):
#   irm https://raw.githubusercontent.com/ahmetxdxd/my-old-tablet-server/main/setup.ps1 | iex
# Downloads the latest release, checks its SHA-256 against the release's SHA256SUMS.txt, unpacks it to
# %LOCALAPPDATA%\MyTabletServer\app, adds the `tablet` command and a Start menu entry, then starts the
# setup wizard. Run it again to update; your settings are kept.
# $env:MTS_VERSION = "4.0.0" picks a version; $env:MTS_FROM = "C:\folder" installs from a folder that
# holds the release zip and SHA256SUMS.txt; $env:MTS_NO_WIZARD = "1" skips the wizard.
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"   # the progress bar makes Invoke-WebRequest very slow

function Install-MyTabletServer {
    $Repo = "ahmetxdxd/my-old-tablet-server"
    $Data = Join-Path $env:LOCALAPPDATA "MyTabletServer"
    $App = Join-Path $Data "app"
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

    $Version = $env:MTS_VERSION
    if (-not $Version -and $env:MTS_FROM) {
        $Found = Get-ChildItem $env:MTS_FROM -Filter "my-tablet-server-*-windows.zip" |
            ForEach-Object { if ($_.Name -match '^my-tablet-server-([0-9.]+)-windows\.zip$') { [version]$Matches[1] } } |
            Sort-Object | Select-Object -Last 1
        if (-not $Found) { throw "No my-tablet-server-<version>-windows.zip in $env:MTS_FROM." }
        $Version = $Found.ToString()
    }
    if (-not $Version) {
        try {
            $Latest = Invoke-RestMethod "https://api.github.com/repos/$Repo/releases/latest" -Headers @{ "User-Agent" = "my-tablet-server-setup" }
        } catch {
            throw "Could not ask GitHub for the latest release. Check the internet connection."
        }
        $Version = $Latest.tag_name.TrimStart("v")
    }
    if ($Version -notmatch '^[0-9]+(\.[0-9]+)*$') { throw "Unexpected version: $Version" }

    $Name = "my-tablet-server-$Version-windows"
    $Tmp = Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString())
    New-Item -ItemType Directory -Path $Tmp | Out-Null
    try {
        $Zip = Join-Path $Tmp "$Name.zip"
        $Sums = Join-Path $Tmp "SHA256SUMS.txt"
        if ($env:MTS_FROM) {
            Write-Host "Installing My Old Tablet Server $Version from $env:MTS_FROM ..."
            Copy-Item (Join-Path $env:MTS_FROM "$Name.zip") $Zip
            Copy-Item (Join-Path $env:MTS_FROM "SHA256SUMS.txt") $Sums
        } else {
            $Base = "https://github.com/$Repo/releases/download/v$Version"
            Write-Host "Downloading My Old Tablet Server $Version ..."
            Invoke-WebRequest "$Base/$Name.zip" -OutFile $Zip -UseBasicParsing
            Invoke-WebRequest "$Base/SHA256SUMS.txt" -OutFile $Sums -UseBasicParsing
        }

        $Want = $null
        foreach ($Line in Get-Content $Sums) {
            $Parts = $Line -split '\s+', 2
            if ($Parts.Count -eq 2 -and $Parts[1].TrimStart("*") -eq "$Name.zip") { $Want = $Parts[0].ToLower() }
        }
        if (-not $Want) { throw "SHA256SUMS.txt does not list $Name.zip." }
        $Got = (Get-FileHash $Zip -Algorithm SHA256).Hash.ToLower()
        if ($Want -ne $Got) { throw "Checksum mismatch for $Name.zip (expected $Want, got $Got). Nothing was changed." }
        Write-Host "Checksum OK."

        $Unpack = Join-Path $Tmp "unpack"
        Expand-Archive $Zip -DestinationPath $Unpack
        $Src = Join-Path $Unpack $Name
        if (-not (Test-Path (Join-Path $Src "pc-core\tablet.py"))) { throw "The download does not look like a release." }

        # A running PC service holds files open: stop it before swapping the folder.
        $Tablet = Join-Path $App "windows\tablet.cmd"
        $WasRunning = $false
        if (Test-Path $Tablet) {
            $WasRunning = ((& $Tablet service status 2>$null) -join "`n") -match "PC agent: running"
            & $Tablet service stop *> $null
        }
        New-Item -ItemType Directory -Force -Path $Data | Out-Null
        $Old = "$App.old"
        if (Test-Path $Old) { Remove-Item $Old -Recurse -Force }
        if (Test-Path $App) { Rename-Item $App $Old }
        Move-Item $Src $App
        if (Test-Path $Old) { Remove-Item $Old -Recurse -Force -ErrorAction SilentlyContinue }
    } finally {
        Remove-Item $Tmp -Recurse -Force -ErrorAction SilentlyContinue
    }

    $Tablet = Join-Path $App "windows\tablet.cmd"
    & $Tablet shortcut
    if ($WasRunning) { & $Tablet service install | Out-Null }

    # `tablet` from any new terminal: the windows folder goes on the user PATH once.
    $Bin = Join-Path $App "windows"
    $UserPath = [string][Environment]::GetEnvironmentVariable("Path", "User")
    if (-not (($UserPath -split ";") -contains $Bin)) {
        [Environment]::SetEnvironmentVariable("Path", (($UserPath.TrimEnd(";"), $Bin) -join ";").TrimStart(";"), "User")
        Write-Host "Added $Bin to your PATH; new terminals know the tablet command."
    }
    $env:Path = "$env:Path;$Bin"

    if (-not (Get-Command adb -ErrorAction SilentlyContinue)) {
        Write-Host "Note: adb is not installed yet. Get `"SDK Platform-Tools`" from developer.android.com and add it to PATH."
    }
    if (-not $env:MTS_NO_WIZARD) {
        Write-Host ""
        & $Tablet setup
    } else {
        Write-Host "Next: tablet setup"
    }
}

Install-MyTabletServer
