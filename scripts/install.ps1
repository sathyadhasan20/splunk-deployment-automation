# Installs Splunk Deployer for the current user on Windows.
#
#   .\scripts\install.ps1                      install from this checkout
#   .\scripts\install.ps1 path\to\file.whl     install from a downloaded release file
#
# It makes a private Python environment in %USERPROFILE%\.splunk-deployer\venv and a
# splunk-deployer.cmd launcher next to it. Nothing is installed system-wide.
# Run it again to upgrade. To remove: delete the venv folder and the launcher.
param([string]$Source = (Split-Path -Parent $PSScriptRoot))

$ErrorActionPreference = 'Stop'
$deployerHome = if ($env:SPLUNK_DEPLOYER_HOME) { $env:SPLUNK_DEPLOYER_HOME } else { Join-Path $HOME '.splunk-deployer' }

$python = $null
foreach ($candidate in @('py', 'python')) {
    if (Get-Command $candidate -ErrorAction SilentlyContinue) { $python = $candidate; break }
}
if (-not $python) { throw 'Python 3.11 or later is needed and was not found. Install it from python.org, then run this again.' }
& $python -c 'import sys; raise SystemExit(sys.version_info < (3, 11))'
if ($LASTEXITCODE) { throw "Python 3.11 or later is needed. Found: $(& $python --version)" }

New-Item -ItemType Directory -Force $deployerHome | Out-Null
$venv = Join-Path $deployerHome 'venv'
& $python -m venv $venv
if ($LASTEXITCODE) { throw 'Could not create a Python environment.' }
$venvPython = Join-Path $venv 'Scripts\python.exe'
& $venvPython -m pip install --quiet --upgrade pip
& $venvPython -m pip install --quiet --upgrade $Source
if ($LASTEXITCODE) { throw 'The installation failed. The messages above say why.' }

$exe = Join-Path $venv 'Scripts\splunk-deployer.exe'
$launcher = Join-Path $deployerHome 'splunk-deployer.cmd'
Set-Content -Path $launcher -Encoding ascii -Value "@echo off`r`n`"$exe`" %*"

"Installed: $(& $exe --version)"
"Start it with:  $launcher --open"
