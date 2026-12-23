# Windows: installs uv, Python 3.13, AntidetectBrowserSolution and its shortcuts. Run it again to update.
# powershell -ExecutionPolicy ByPass -c "irm https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/releases/latest/download/install.ps1 | iex"

# Windows PowerShell 5.1 may offer only TLS 1.0, which GitHub and astral.sh refuse.
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

# A failed native command does not stop the script by itself, and 'exit' would close the window of 'irm | iex'.
function Invoke-Checked {
    param([string]$Command, [string[]]$Arguments)
    & $Command @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Command $($Arguments -join ' ') failed with exit code $LASTEXITCODE"
    }
}

# Smart App Control is on at 1. A Windows without it has no such value, and the installation goes on either way.
$appControl = 0
try {
    $policyPath = 'HKLM:\SYSTEM\CurrentControlSet\Control\CI\Policy'
    $appControl = Get-ItemPropertyValue -Path $policyPath -Name VerifiedAndReputablePolicyState -ErrorAction Stop
} catch { }
if ($appControl -eq 1) {
    Write-Host 'Warning: Smart App Control of Windows is on. It can block AntidetectBrowserSolution and abs,'
    Write-Host 'which have no signature. The installation goes on, but they may not start.'
}

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host 'Installing uv, the Python package manager of Astral...'
    Invoke-Checked powershell @('-NoProfile', '-ExecutionPolicy', 'ByPass', '-Command', 'irm https://astral.sh/uv/install.ps1 | iex')
    # The uv installer adds its folder to the PATH of new windows only.
    $env:Path = "$env:USERPROFILE\.local\bin;" + [Environment]::GetEnvironmentVariable('Path', 'User') + ";$env:Path"
}

# update-shell writes the tool folder into the user PATH only while it is not on PATH yet.
Invoke-Checked uv @('tool', 'update-shell')
$env:Path = (uv tool dir --bin) + ";$env:Path"

# Windows does not replace the files of a running program: uv would stop halfway and leave a broken app.
$toolPath = Join-Path (Join-Path (uv tool dir) 'antidetect') ''
if (Get-Process | Where-Object { $_.Path -and $_.Path.StartsWith($toolPath, 'OrdinalIgnoreCase') }) {
    throw 'AntidetectBrowserSolution is open: quit it, then run this script again.'
}

Write-Host 'Installing AntidetectBrowserSolution with Python 3.13...'
Invoke-Checked uv @('tool', 'install', '--upgrade', '--python', '3.13', 'antidetect[native]')

$browsers = antidetect browsers
if ($LASTEXITCODE -ne 0) {
    throw "antidetect browsers failed with exit code $LASTEXITCODE"
}
if (-not ($browsers -match '^chrome\s+ready')) {
    Write-Host 'Google Chrome not found: downloading Chromium for the chromium browser...'
    Invoke-Checked antidetect @('browsers', '--install')
}

Invoke-Checked antidetect @('shortcut')
Write-Host ''
Write-Host 'AntidetectBrowserSolution is installed. Start it from the Start menu or the desktop,'
Write-Host 'or run "antidetect" in a new window. Run this script again to update it.'
