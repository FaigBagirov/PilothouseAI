# Starts the enabled services (LiteLLM gateway, bridge, web) detached. Safe to run twice.
#   scripts\start.ps1 [-Service web|bridge|litellm|all] [-Config path\to\config.toml]
param([string]$Service = "all", [string]$Config = "")
$root = Split-Path -Parent $PSScriptRoot
$py = if (Test-Path "$root\venv\Scripts\python.exe") { "$root\venv\Scripts\python.exe" } else { "python" }
if (-not $Config) { $Config = Join-Path $root "config.toml" }
& $py "$root\run.py" start $Service --config $Config
exit $LASTEXITCODE
