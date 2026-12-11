# Build SlideMate for Windows: dist\SlideMate-<version>-Windows-Setup.exe
#
#   powershell -ExecutionPolicy Bypass -File scripts\build-windows.ps1            (installer)
#   powershell -ExecutionPolicy Bypass -File scripts\build-windows.ps1 -NoInstaller  (just build\windows)
#
# build\windows holds what gets installed: a standalone Python (python-build-standalone, checksum pinned) with
# pypdf added (reading slide text without poppler), the server, the launcher and the icon. Inno Setup 6 turns it
# into the installer; it is installed with Chocolatey if it is missing (as on a fresh GitHub runner).
# Keep this file ASCII: Windows PowerShell 5.1 reads BOM-less scripts in the ANSI code page.
param([switch]$NoInstaller)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$Version = (Get-Content VERSION -Raw).Trim()

$PyVersion = '3.13.16'; $PyBuild = '20261013'
$PySha = '7aba3985d4cee1c7cacb963ca6aa08a5d3e695d7f9609d9fabc56f22ddcf5a06'
$PypdfSpec = 'pypdf==7.3.1'

$Out = Join-Path $Root 'build\windows'
$Cache = Join-Path $Root 'build\cache'
if (Test-Path $Out) { Remove-Item -Recurse -Force $Out }
New-Item -ItemType Directory -Force -Path $Out, $Cache | Out-Null

Write-Host "* Python $PyVersion"
$tgz = Join-Path $Cache "cpython-$PyVersion+$PyBuild-windows.tar.gz"
if (-not (Test-Path $tgz) -or (Get-FileHash $tgz -Algorithm SHA256).Hash.ToLower() -ne $PySha) {
  $url = "https://github.com/astral-sh/python-build-standalone/releases/download/$PyBuild/cpython-$PyVersion+$PyBuild-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"
  Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $tgz
  if ((Get-FileHash $tgz -Algorithm SHA256).Hash.ToLower() -ne $PySha) { throw 'The Python download failed its checksum' }
}
tar -xzf $tgz -C $Out
if ($LASTEXITCODE) { throw 'Could not unpack Python' }
$Py = Join-Path $Out 'python'
foreach ($d in @('include', 'Lib\test', 'Lib\idlelib', 'Lib\turtledemo', 'Lib\lib2to3', 'Lib\pydoc_data', 'Lib\venv')) {
  $p = Join-Path $Py $d
  if (Test-Path $p) { Remove-Item -Recurse -Force $p }
}
Remove-Item -Force -ErrorAction SilentlyContinue (Join-Path $Py 'Lib\turtle.py')

Write-Host "* $PypdfSpec"
& "$Py\python.exe" -m pip install --quiet --disable-pip-version-check --no-deps --no-compile $PypdfSpec
if ($LASTEXITCODE) { throw 'pip install failed' }
& "$Py\python.exe" -m pip uninstall --quiet --yes pip
foreach ($d in @('Lib\ensurepip', 'Scripts')) {
  $p = Join-Path $Py $d
  if (Test-Path $p) { Remove-Item -Recurse -Force $p }
}

Write-Host '* Server and launcher'
robocopy server (Join-Path $Out 'server') /E /XD __pycache__ /XF *.pyc /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { throw "Copying the server failed ($LASTEXITCODE)" }
$global:LASTEXITCODE = 0
Copy-Item windows\launcher.pyw, windows\SlideMate.ico, VERSION $Out
& "$Py\python.exe" -c "import sys; sys.path.insert(0, r'$Out\server'); import plat, config, server; print('  imports ok,', plat.NAME)"
if ($LASTEXITCODE) { throw 'The bundled Python cannot import the server' }

if ($NoInstaller) { Write-Host "Built $Out"; exit 0 }

Write-Host '* Installer'
$iscc = @((Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'), (Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe'),
          (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe')) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) {
  choco install innosetup -y --no-progress | Out-Null
  $iscc = Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'
}
New-Item -ItemType Directory -Force -Path dist | Out-Null
& $iscc /Q "/DAppVersion=$Version" windows\SlideMate.iss
if ($LASTEXITCODE) { throw 'Inno Setup failed' }
Write-Host "Built dist\SlideMate-$Version-Windows-Setup.exe"
