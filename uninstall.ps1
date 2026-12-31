<#
.SYNOPSIS
  Removes what install.ps1 created: stops the services this install started, removes the scheduled task and the shortcuts that were
  recorded in .pilothouse-install.json, deletes the virtual environments and (unless -KeepData) the data, config.toml and .env.

.DESCRIPTION
  * In-place installs (the install folder is your checkout): the program files stay, only what the installer added is removed.
  * Copied installs (-InstallDir was a separate folder): the whole folder is removed. With -KeepData the data folder, config.toml
    and .env are kept.
  Chats and secrets are deleted unless you pass -KeepData; interactively you are asked first.

.EXAMPLE
  .\uninstall.ps1                 asks
  .\uninstall.ps1 -Yes            no questions, removes everything it created
  .\uninstall.ps1 -Yes -KeepData  keeps data\, config.toml, .env
  .\uninstall.ps1 -DryRun         shows what would happen
#>
[CmdletBinding()]
param(
    [string]$InstallDir = "",
    [Alias("NonInteractive")][switch]$Yes,
    [switch]$KeepData,
    [switch]$DryRun,
    [switch]$Force
)
$ErrorActionPreference = "Stop"
function Say([string]$m) { Write-Host $m }
function Ok([string]$m) { Write-Host "   [ok] $m" -ForegroundColor Green }
function Warn([string]$m) { Write-Host "   [!]  $m" -ForegroundColor Yellow }
function Die([string]$m) { Write-Host "ERROR: $m" -ForegroundColor Red; exit 1 }
function Do-Remove([string]$path) {
    if (-not (Test-Path -LiteralPath $path)) { return }
    if ($DryRun) { Say "   DRY RUN: would remove $path"; return }
    Remove-Item -LiteralPath $path -Recurse -Force
    Say "   removed $path"
}

$here = if ($PSScriptRoot) { $PSScriptRoot } else { (Get-Location).Path }
if (-not $InstallDir) { $InstallDir = $here }
if (-not (Test-Path $InstallDir)) { Die "No such folder: $InstallDir" }
$Root = (Resolve-Path $InstallDir).Path.TrimEnd('\')
$manifestPath = Join-Path $Root ".pilothouse-install.json"
if (-not (Test-Path (Join-Path $Root "run.py"))) { Die "$Root does not look like a PilothouseAI folder (no run.py)." }
if ((Split-Path $Root -Parent) -eq $null -or $Root.Length -le 3) { Die "Refusing to work on a drive root." }
$m = $null
if (Test-Path $manifestPath) { $m = Get-Content $manifestPath -Raw | ConvertFrom-Json }
elseif (-not $Force) { Die "No install record (.pilothouse-install.json) in $Root. Nothing was installed here by install.ps1, or it was removed. Use -Force to clean the usual folders anyway." }
$inPlace = -not ($m -and $m.mode -eq "copy")        # only a record that says "copy" lets the whole folder go; anything else is treated as in-place
Say "Uninstalling PilothouseAI from $Root ($(if ($inPlace) { 'in-place install: program files stay' } else { 'copied install: the folder is removed' }))"

function Ask([string]$q) {
    $r = $null
    try { $r = Read-Host $q } catch { $r = $null }
    if ($null -eq $r) { Die "No interactive console to ask: '$q'. Nothing was changed. Re-run with -Yes (add -KeepData to keep your chats and config), or with -DryRun to preview." }
    return ([string]$r).Trim()
}

if (-not $Yes -and -not $DryRun) {
    if (-not $KeepData) {
        $a = Ask "Also delete your chats, config.toml and secrets (.env)? [y/N]"
        if ($a -notmatch "^(y|yes)$") { $KeepData = $true }
    }
    $a = Ask "Remove PilothouseAI from $Root now? [y/N]"
    if ($a -notmatch "^(y|yes)$") { Say "Nothing changed."; exit 0 }
}

# 1. services
$venvPy = Join-Path $Root "venv\Scripts\python.exe"
if (Test-Path $venvPy) {
    Say "Stopping services started by this install ..."
    if ($DryRun) { Say "   DRY RUN: run.py stop" }
    else { Push-Location $Root; try { & $venvPy (Join-Path $Root "run.py") stop } catch { Warn "stop: $_" } finally { Pop-Location } }
}

# 2. scheduled task
if ($m -and $m.task) {
    Say "Removing scheduled task '$($m.task)' ..."
    $args2 = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", (Join-Path $Root "scripts\install-task.ps1"), "-TaskName", $m.task, "-Remove")
    if ($DryRun) { $args2 += "-DryRun" }
    try { & powershell.exe @args2 } catch { Warn "task removal: $_" }
}

# 3. shortcuts
if ($m -and $m.shortcut) {
    foreach ($s in @($m.shortcut)) {
        Do-Remove $s
        $dir = Split-Path $s -Parent
        if ((Split-Path $dir -Leaf) -eq "PilothouseAI" -and (Test-Path $dir) -and -not (Get-ChildItem -LiteralPath $dir -Force)) { Do-Remove $dir }
    }
}

# 4. files
Set-Location (Split-Path $Root -Parent)          # never stand inside the folder being deleted
$generated = "venv", "venv-litellm", "tts\venv", "_download", ".pilothouse-install.json", "scripts\PilothouseAI.cmd", "scripts\Stop-PilothouseAI.cmd"
$userData = "data", "config.toml", ".env"
if ($inPlace) {
    foreach ($g in $generated) { Do-Remove (Join-Path $Root $g) }
    if (-not $KeepData) { foreach ($u in $userData) { Do-Remove (Join-Path $Root $u) } }
    Get-ChildItem -LiteralPath $Root -Recurse -Directory -Force -Filter "__pycache__" -ErrorAction SilentlyContinue | ForEach-Object { Do-Remove $_.FullName }
} elseif (-not $KeepData) {
    Do-Remove $Root
} else {
    foreach ($item in Get-ChildItem -LiteralPath $Root -Force) {
        if ($userData -contains $item.Name) { continue }
        Do-Remove $item.FullName
    }
}
if (-not $DryRun) {
    Say ""
    if (Test-Path $Root) {
        $left = @(Get-ChildItem -LiteralPath $Root -Force | Select-Object -ExpandProperty Name)
        Say "Left in ${Root}: $($left -join ', ')"
    } else { Ok "the install folder is gone" }
}
Say "Done. Python itself, Claude Code and your Claude sessions were not touched."
