$ErrorActionPreference = "Stop"

if ([System.Environment]::OSVersion.Platform -ne [System.PlatformID]::Win32NT) {
    throw "The V5 executable must be built on 64-bit Windows. PyInstaller does not cross-compile from macOS."
}

$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$BuildVenv = Join-Path $ProjectRoot ".venv-windows-build-v5"
$SpecFile = Join-Path $PSScriptRoot "moke_control_v5.spec"
$InstallerScript = Join-Path $PSScriptRoot "MOKE_Control_V5.iss"
$Requirements = Join-Path $PSScriptRoot "requirements-build-v5.txt"
$OfflineBuildWheels = Join-Path $PSScriptRoot "build-wheelhouse"

Set-Location $ProjectRoot

if (-not (Test-Path $BuildVenv)) {
    $PrivatePython = Join-Path $ProjectRoot "runtime\python.exe"
    $Created = $false
    if (Get-Command py -ErrorAction SilentlyContinue) {
        # Run the probe through cmd.exe so a py launcher with no 3.12 runtime
        # cannot turn its diagnostic stderr into a terminating PowerShell error.
        & cmd.exe /d /c 'py -3.12 -c "import sys; raise SystemExit(sys.version_info[:2] != (3, 12))" >nul 2>nul'
        if ($LASTEXITCODE -eq 0) {
            Write-Host "Using installed Python 3.12 through the Windows py launcher." -ForegroundColor Cyan
            & py -3.12 -m venv $BuildVenv
            $Created = $true
        }
    }
    if (-not $Created -and (Get-Command python -ErrorAction SilentlyContinue)) {
        & cmd.exe /d /c 'python -c "import sys; raise SystemExit(sys.version_info[:2] != (3, 12))" >nul 2>nul'
        if ($LASTEXITCODE -eq 0) {
            Write-Host "Using installed Python 3.12 from PATH." -ForegroundColor Cyan
            & python -m venv $BuildVenv
            $Created = $true
        }
    }
    if (-not $Created -and (Test-Path $PrivatePython)) {
        Write-Host "Using the private portable Python runtime." -ForegroundColor Cyan
        & $PrivatePython -m venv $BuildVenv
        $Created = $true
    }
    if (-not $Created) {
        throw "Python 3.12 was not found. Install Python 3.12 or run SETUP_PORTABLE_RUNTIME_V5.bat first."
    }
}

$Python = Join-Path $BuildVenv "Scripts\python.exe"
if (-not (Test-Path $Python)) {
    throw "Python 3.12 could not create the Windows build environment."
}

if (Test-Path $OfflineBuildWheels) {
    & $Python -m pip install --disable-pip-version-check --no-index `
        --find-links $OfflineBuildWheels -r $Requirements
} else {
    & $Python -m pip install --upgrade pip
    & $Python -m pip install -r $Requirements
}

& $Python -m PyInstaller --noconfirm --clean $SpecFile

$AppExe = Join-Path $ProjectRoot "dist\MOKE_Control_V5\MOKE_Control_V5.exe"
if (-not (Test-Path $AppExe)) {
    throw "PyInstaller completed without creating $AppExe"
}

$InnoCandidates = @(
    (Join-Path $PSScriptRoot "inno\ISCC.exe"),
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles(x86)\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
)
$Iscc = $InnoCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $Iscc) {
    throw "Inno Setup 6 was not found. Install it or place its portable compiler under packaging\windows\inno."
}

& $Iscc $InstallerScript

$Installer = Join-Path $ProjectRoot "dist\installer\Amity_MOKE_Control_V5_Setup.exe"
if (-not (Test-Path $Installer)) {
    throw "Inno Setup completed without creating $Installer"
}

$Hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $Installer).Hash.ToLowerInvariant()
Set-Content -LiteralPath "$Installer.sha256" -Value "$Hash  Amity_MOKE_Control_V5_Setup.exe" -Encoding ascii

Write-Host "V5 installer created: $Installer" -ForegroundColor Green
Write-Host "SHA-256: $Hash" -ForegroundColor Green
