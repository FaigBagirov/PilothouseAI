# Stops ONLY the services that run.py started (pid files). Console hosts of the bridge are not touched on purpose:
# they keep your Claude sessions alive across a bridge restart.
param([string]$Service = "all", [string]$Config = "")
$root = Split-Path -Parent $PSScriptRoot
$py = if (Test-Path "$root\venv\Scripts\python.exe") { "$root\venv\Scripts\python.exe" } else { "python" }
if (-not $Config) { $Config = Join-Path $root "config.toml" }
& $py "$root\run.py" stop $Service --config $Config
exit $LASTEXITCODE
