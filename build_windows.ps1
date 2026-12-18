$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
if ($env:OS -ne 'Windows_NT') { throw 'Run this script on Windows 10/11.' }
py -3.12 -m pip install --upgrade pip
py -3.12 -m pip install -r requirements-build.txt
py -3.12 -m PyInstaller --noconfirm --clean --onefile --windowed --name ParkingManager --collect-all keyring --add-data 'assets;assets' parking_manager.py
$iscc = @("$env:ProgramFiles\Inno Setup 6\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (!$iscc) { throw 'Install Inno Setup 6 first.' }
& $iscc 'ParkingManager.iss'
Write-Host 'Installer: Output\ParkingManager-Setup.exe' -ForegroundColor Green
