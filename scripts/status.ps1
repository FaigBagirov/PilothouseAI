param([string]$Config = "")
$root = Split-Path -Parent $PSScriptRoot
$py = if (Test-Path "$root\venv\Scripts\python.exe") { "$root\venv\Scripts\python.exe" } else { "python" }
if (-not $Config) { $Config = Join-Path $root "config.toml" }
& $py "$root\run.py" status --config $Config
