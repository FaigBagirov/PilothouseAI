<#
.SYNOPSIS
  PilothouseAI installer for Windows (PowerShell 5.1+). Interactive by default, fully scriptable with flags / environment variables.

.DESCRIPTION
  Checks Python 3.10+, makes a virtual environment inside the install folder, installs the requirements, looks for Claude Code,
  asks for provider API keys and a web password (typed input is hidden; the password is stored as a salted hash), generates the bridge
  token and a gateway key, writes config.toml and .env, optionally installs the Silero text-to-speech server, and - only if you say yes -
  registers a logon task and creates shortcuts. Running it again updates the code and keeps your config, keys and data.

  Nothing is installed system-wide, no administrator rights are needed, and nothing leaves the install folder except the
  (optional) scheduled task and shortcuts, which are recorded so uninstall.ps1 can remove them.

.EXAMPLE
  .\install.ps1                                   interactive, installs into this folder
  .\install.ps1 -InstallDir D:\Apps\PilothouseAI  copies the program there and installs it there
  .\install.ps1 -NonInteractive -Litellm no -Tts no -WebPort 8185      CI style; password / keys from the environment (see below)

  Environment variables:
    PILOTHOUSE_WEB_PASSWORD       the web password (otherwise a random one is generated and shown once)
    GROQ_API_KEY GEMINI_API_KEY OPENROUTER_API_KEY NVIDIA_API_KEY DEEPSEEK_API_KEY     provider keys; copied into .env ONLY with -ImportEnvKeys
#>
[CmdletBinding()]
param(
    [string]$InstallDir = "",
    [Alias("Yes")][switch]$NonInteractive,
    [switch]$Interactive,                      # ask questions even when input is redirected (tests / piped answers)
    [int]$WebPort = 0,
    [int]$BridgePort = 0,
    [int]$LitellmPort = 0,
    [int]$TtsPort = 0,
    [ValidateSet("ask", "yes", "no")][string]$Litellm = "ask",
    [ValidateSet("ask", "yes", "no")][string]$Tts = "ask",
    [ValidateSet("auto", "cpu", "cuda")][string]$TtsDevice = "auto",
    [ValidateSet("ask", "yes", "no")][string]$Autostart = "ask",
    [ValidateSet("ask", "yes", "no")][string]$Shortcuts = "ask",
    [ValidateSet("auto", "on", "off")][string]$Bridge = "auto",
    [switch]$NoAuth,
    [switch]$ImportEnvKeys,                    # also take provider keys (GROQ_API_KEY ...) from this process's environment; off by default
    [switch]$ResetConfig,
    [switch]$Start,
    [switch]$DryRunSystem,
    [string]$ShortcutRoot = "",
    [string]$TaskName = "PilothouseAI",
    [string]$Python = "",
    [string]$SourceUrl = "https://github.com/FaigBagirov/PilothouseAI/archive/refs/heads/main.zip"
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$env:PIP_DISABLE_PIP_VERSION_CHECK = "1"
$env:PYTHONUTF8 = "1"

# ------------------------------------------------------------------------------------------------ helpers
if (-not $Interactive -and ([Console]::IsInputRedirected -or -not [Environment]::UserInteractive)) { $NonInteractive = $true }
function Say([string]$m) { Write-Host $m }
function Step([string]$m) { Write-Host ""; Write-Host "== $m" -ForegroundColor Cyan }
function Ok([string]$m) { Write-Host "   [ok] $m" -ForegroundColor Green }
function Warn([string]$m) { Write-Host "   [!]  $m" -ForegroundColor Yellow }
function Die([string]$m) { Write-Host ""; Write-Host "ERROR: $m" -ForegroundColor Red; exit 1 }

function Invoke-Tool([string]$exe, [string[]]$argv) {
    & $exe @argv
    if ($LASTEXITCODE -ne 0) { throw "command failed ($LASTEXITCODE): $exe $($argv -join ' ')" }
}

# yes/no question; $mode is the parameter value (ask / yes / no); in non-interactive mode "ask" falls back to $defNon
function Decide([string]$mode, [string]$question, [bool]$defInteractive, [bool]$defNon) {
    if ($mode -eq "yes") { return $true }
    if ($mode -eq "no") { return $false }
    if ($NonInteractive) { return $defNon }
    $hint = if ($defInteractive) { "Y/n" } else { "y/N" }
    $a = (Read-Host "$question [$hint]").Trim()
    if (-not $a) { return $defInteractive }
    return ($a -match "^(y|yes|j|da)$")
}

function Read-Secret([string]$prompt) {
    if ([Console]::IsInputRedirected) { return (Read-Host -Prompt $prompt) }          # piped answers: nothing is echoed anyway
    $s = Read-Host -Prompt $prompt -AsSecureString
    $b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($s)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }
}

# ph_setup.py with secrets passed through process-local environment variables (never on the command line)
function Invoke-Setup([string[]]$argv, [hashtable]$secrets = @{}) {
    foreach ($k in $secrets.Keys) { Set-Item -Path "Env:PH_IN_$k" -Value $secrets[$k] }
    try { & $script:VenvPy -I (Join-Path $script:Root "scripts\ph_setup.py") @argv; if ($LASTEXITCODE -ne 0) { throw "ph_setup failed: $($argv[0])" } }
    finally { foreach ($k in $secrets.Keys) { Remove-Item -Path "Env:PH_IN_$k" -ErrorAction SilentlyContinue } }
}

function Test-Setup([string[]]$argv) {            # exit-code questions (has-env, port-free)
    & $script:VenvPy -I (Join-Path $script:Root "scripts\ph_setup.py") @argv | Out-Null
    return ($LASTEXITCODE -eq 0)
}

# ------------------------------------------------------------------------------------------------ 0. where from, where to
Step "PilothouseAI installer"
$here = if ($PSScriptRoot) { $PSScriptRoot } else { "" }
$haveSource = $here -and (Test-Path (Join-Path $here "run.py")) -and (Test-Path (Join-Path $here "web\server.py"))
if (-not $InstallDir) { $InstallDir = if ($haveSource) { $here } else { Join-Path $HOME "PilothouseAI" } }
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
$Root = (Resolve-Path $InstallDir).Path
Say "Install folder: $Root"

$Source = $here
if (-not $haveSource) {
    if ($SourceUrl -match "<user>") { Die "This script was not started from a PilothouseAI checkout and no real -SourceUrl is set. Download the project (zip or git clone) and run install.ps1 from inside it." }
    Step "Downloading the program"
    $dl = Join-Path $Root "_download"
    New-Item -ItemType Directory -Force -Path $dl | Out-Null
    $zip = Join-Path $dl "src.zip"
    Invoke-WebRequest -Uri $SourceUrl -OutFile $zip -UseBasicParsing
    Expand-Archive -Path $zip -DestinationPath $dl -Force
    $first = Get-ChildItem $dl -Directory | Select-Object -First 1
    if (-not $first -or -not (Test-Path (Join-Path $first.FullName "run.py"))) { Die "The downloaded archive does not look like PilothouseAI." }
    $Source = $first.FullName
    Ok "downloaded"
}
$InPlace = ((Resolve-Path $Source).Path.TrimEnd('\') -ieq $Root.TrimEnd('\'))

# ------------------------------------------------------------------------------------------------ 1. Python
Step "Python 3.10 or newer"
function Find-Python {
    $cands = @()
    if ($Python) { $cands += , @($Python) }
    if (Get-Command py.exe -ErrorAction SilentlyContinue) { $cands += , @("py.exe", "-3") }
    foreach ($n in "python.exe", "python3.exe") { if (Get-Command $n -ErrorAction SilentlyContinue) { $cands += , @($n) } }
    foreach ($c in $cands) {
        try {
            $exe = $c[0]; $pre = @(); if ($c.Count -gt 1) { $pre = $c[1..($c.Count - 1)] }
            $out = & $exe @pre -c "import sys;print('%d.%d|%s' % (sys.version_info[0], sys.version_info[1], sys.executable))" 2>$null
            if ($LASTEXITCODE -eq 0 -and "$out" -match "^(\d+)\.(\d+)\|(.+)$") {          # the Microsoft Store stub prints something else
                $ver = [version]("$($Matches[1]).$($Matches[2])")
                if ($ver -ge [version]"3.10") { return @{ Path = $Matches[3].Trim(); Version = $ver } }
            }
        } catch { }
    }
    return $null
}
$py = Find-Python
if (-not $py) {
    Die ("Python 3.10 or newer was not found.`n  Install it from https://www.python.org/downloads/windows/ (tick 'Add python.exe to PATH'),`n  or run: winget install Python.Python.3.12`n  then start this installer again. (Use -Python <path> to point at a specific python.exe.)")
}
$SysPy = $py.Path
Ok "Python $($py.Version) at $SysPy"
& $SysPy -c "import venv, ensurepip" 2>$null
if ($LASTEXITCODE -ne 0) { Die "This Python has no 'venv' / 'ensurepip' module. Reinstall Python from python.org with the default options." }

# ------------------------------------------------------------------------------------------------ 2. program files
if (-not $InPlace) {
    Step "Copying the program files"
    $items = "run.py", "web", "bridge", "scripts", "tts", "docs", "config.example.toml", ".env.example", "requirements.txt",
             "requirements-litellm.txt", "requirements-openhands.txt", "LICENSE", "README.md", "install.ps1", "install.cmd", "install.sh",
             "uninstall.ps1", "uninstall.sh"
    foreach ($i in $items) {
        $from = Join-Path $Source $i
        if (-not (Test-Path $from)) { continue }
        $to = Join-Path $Root $i
        if ((Get-Item $from).PSIsContainer) {
            $null = robocopy $from $to /E /NFL /NDL /NJH /NJS /NP /XD __pycache__ models venv /XF *.pyc
            if ($LASTEXITCODE -ge 8) { Die "copy of $i failed (robocopy $LASTEXITCODE)" }
        } else { Copy-Item -Force $from $to }
    }
    $global:LASTEXITCODE = 0
    Ok "program files are in $Root"
} else { Ok "installing in place (this folder is the program folder)" }

# ------------------------------------------------------------------------------------------------ 3. venv + requirements
Step "Virtual environment and packages"
$Venv = Join-Path $Root "venv"
$VenvPy = Join-Path $Venv "Scripts\python.exe"
if (-not (Test-Path $VenvPy)) { Invoke-Tool $SysPy @("-m", "venv", $Venv); Ok "created $Venv" } else { Ok "venv exists, reusing" }
Invoke-Tool $VenvPy @("-m", "pip", "install", "--upgrade", "--progress-bar", "off", "pip")
Invoke-Tool $VenvPy @("-m", "pip", "install", "--progress-bar", "off", "-r", (Join-Path $Root "requirements.txt"))
Ok "web server and launcher packages installed"

$Manifest = @("--root", $Root)
$freshCfg = $ResetConfig -or -not (Test-Path (Join-Path $Root "config.toml"))      # an existing config.toml is kept; only explicit options change it
Invoke-Setup (@("manifest") + $Manifest + @("--set", "mode=$(if ($InPlace) { 'inplace' } else { 'copy' })", "--add", "created=venv", "--add", "created=data", "--add", "created=config.toml", "--add", "created=.env"))

# ------------------------------------------------------------------------------------------------ 4. LiteLLM gateway
Step "LiteLLM gateway (routes the chat to the model providers)"
$cfgArgs = @()
$litellmWas = Test-Path (Join-Path $Root "venv-litellm\Scripts\python.exe")
$doLitellm = Decide $Litellm "Install the LiteLLM gateway into its own environment (large download, needed for the chat page)?" ($freshCfg -or $litellmWas) ($freshCfg -or $litellmWas)
if ($doLitellm) {
    $LvPy = Join-Path $Root "venv-litellm\Scripts\python.exe"
    if (-not (Test-Path $LvPy)) { Invoke-Tool $SysPy @("-m", "venv", (Join-Path $Root "venv-litellm")) }
    Invoke-Tool $LvPy @("-m", "pip", "install", "--upgrade", "--progress-bar", "off", "pip")
    Invoke-Tool $LvPy @("-m", "pip", "install", "--progress-bar", "off", "-r", (Join-Path $Root "requirements-litellm.txt"))
    $lexe = Join-Path $Root "venv-litellm\Scripts\litellm.exe"
    if (-not (Test-Path $lexe)) { Die "litellm.exe was not created in venv-litellm\Scripts" }
    $cfgArgs += @("--litellm", "on", "--litellm-command", $lexe)
    Invoke-Setup (@("manifest") + $Manifest + @("--add", "created=venv-litellm"))
    Ok "LiteLLM installed"
} else {
    if ($freshCfg -or $Litellm -eq "no") { $cfgArgs += @("--litellm", "off") }
    Warn "LiteLLM skipped. The chat page needs a gateway: install one yourself and set [litellm] url in config.toml, or re-run this installer."
}

# ------------------------------------------------------------------------------------------------ 5. Claude Code
Step "Claude Code"
$claude = $null
$cmd = Get-Command claude -ErrorAction SilentlyContinue
if ($cmd) { $claude = $cmd.Source }
if (-not $claude) {
    foreach ($p in @("$HOME\.local\bin\claude.exe", "$env:LOCALAPPDATA\Programs\claude\claude.exe", "$env:LOCALAPPDATA\AnthropicClaude\claude.exe", "$env:APPDATA\npm\claude.cmd")) {
        if ($p -and (Test-Path $p)) { $claude = $p; break }
    }
}
$claudeOnPath = [bool]$cmd
if ($claude) {
    $ver = ""
    try { $ver = (& $claude --version 2>$null | Select-Object -First 1) } catch { }
    Ok "found $claude $ver"
    if (-not $claudeOnPath) { $cfgArgs += @("--claude-exe", $claude) }
} else {
    Warn "Claude Code ('claude') was not found. The 'Claude sessions' page will be empty until you install it (https://docs.claude.com/en/docs/claude-code)."
    Warn "The free-models chat works without it. Run this installer again after installing Claude Code."
}
$bridgeOn = switch ($Bridge) { "on" { $true } "off" { $false } default { [bool]$claude } }
if ($freshCfg -or $Bridge -ne "auto") { $cfgArgs += @("--bridge", $(if ($bridgeOn) { "on" } else { "off" })) }
if (-not $bridgeOn) { Warn "The bridge is switched off in config.toml ([bridge] enabled = false)." }

# ------------------------------------------------------------------------------------------------ 6. config.toml (ports)
Step "Configuration"
if ($ResetConfig) { $cfgArgs += "--reset" }
$ports = [ordered]@{ web = $WebPort; bridge = $BridgePort; litellm = $LitellmPort; tts = $TtsPort }
if (-not $NonInteractive -and -not ($WebPort -or $BridgePort -or $LitellmPort)) {
    if (Decide "ask" "Use the default ports (web 8085, bridge 8786, LiteLLM 8090)?" $true $true) { } else {
        foreach ($k in "web", "bridge", "litellm") {
            $def = @{ web = 8085; bridge = 8786; litellm = 8090 }[$k]
            $a = (Read-Host "Port for $k [$def]").Trim()
            if ($a -match "^\d+$") { $ports[$k] = [int]$a }
        }
    }
}
foreach ($k in $ports.Keys) { if ($ports[$k] -gt 0) { $cfgArgs += @("--$k-port", [string]$ports[$k]) } }
if ($NoAuth) { $cfgArgs += @("--auth", "off") } elseif ($freshCfg) { $cfgArgs += @("--auth", "on") }
Invoke-Setup (@("init-config", "--root", $Root) + $cfgArgs)
$enabledSvc = @{ web = $true; bridge = $bridgeOn; litellm = ((& $VenvPy -I (Join-Path $Root "scripts\ph_setup.py") get --root $Root --key litellm.enabled) -eq "true") }
foreach ($k in "web", "bridge", "litellm") {
    $p = (& $VenvPy -I (Join-Path $Root "scripts\ph_setup.py") get --root $Root --key "$k.port")
    $ports[$k] = [int]$p
    if ($enabledSvc[$k] -and -not (Test-Setup @("port-free", $p))) { Warn "port $p ($k) already answers - choose another one with -$((Get-Culture).TextInfo.ToTitleCase($k))Port if this is not an earlier PilothouseAI." }
}
Ok "config.toml ready (web $($ports.web), bridge $($ports.bridge), litellm $($ports.litellm))"

# ------------------------------------------------------------------------------------------------ 7. secrets
Step "Secrets (.env) - typed input is hidden and never shown or logged"
$EnvFile = Join-Path $Root ".env"
$keyNames = "GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "NVIDIA_API_KEY", "DEEPSEEK_API_KEY"
$secrets = @{}
foreach ($k in $keyNames) {
    $v = if ($ImportEnvKeys) { [Environment]::GetEnvironmentVariable($k) } else { "" }       # never copied from the environment unless asked
    if (-not $NonInteractive) {
        $have = Test-Setup @("has-env", "--file", $EnvFile, "--name", $k)
        $hint = if ($have) { "Enter keeps the current key" } elseif ($v) { "Enter imports `$env:$k" } else { "Enter skips" }
        $typed = Read-Secret "$k ($hint)"
        if ($typed) { $v = $typed } elseif ($have) { $v = "" }
    }
    if ($v) { $secrets[$k] = $v }
}
if ($secrets.Count -gt 0) { Invoke-Setup @("set-env", "--file", $EnvFile, "--keys", ($secrets.Keys -join ","), "--overwrite") $secrets }
else { Invoke-Setup @("set-env", "--file", $EnvFile, "--keys", "NONE") }       # creates .env from the template
$secrets = $null
Invoke-Setup @("gen-key", "--file", $EnvFile, "--name", "LITELLM_MASTER_KEY", "--prefix", "sk-ph-")
Invoke-Setup @("bridge-token", "--root", $Root)

$shownPassword = ""
if (-not $NoAuth) {
    $pw = $env:PILOTHOUSE_WEB_PASSWORD
    $haveHash = Test-Setup @("has-env", "--file", $EnvFile, "--name", "WEB_SIMPLE_PASSWORD_HASH")
    if (-not $NonInteractive -and -not $pw) {
        if ($haveHash) {
            $typed = Read-Secret "Web password (Enter keeps the current one)"
            if ($typed) { $pw = $typed }
        } else {
            while ($true) {
                $p1 = Read-Secret "Choose a web password (Enter generates a random one)"
                if (-not $p1) { break }
                $p2 = Read-Secret "Repeat the password"
                if ($p1 -ceq $p2) { $pw = $p1; break }
                Warn "The two entries differ, try again."
            }
        }
    }
    if (-not $pw -and -not $haveHash) {
        $pw = (& $VenvPy -I (Join-Path $Root "scripts\ph_setup.py") rand-password)
        $shownPassword = $pw
    }
    if ($pw) { Invoke-Setup @("set-password", "--file", $EnvFile) @{ WEB_PASSWORD = $pw } } else { Ok "keeping the current web password" }
    $pw = $null
} else { Warn "Login is OFF (-NoAuth). The web server will only start on a loopback address (127.0.0.1 / ::1); any other [web] host is refused." }

# ------------------------------------------------------------------------------------------------ 8. optional TTS
Step "Text to speech (optional)"
$ttsWas = ((& $VenvPy -I (Join-Path $Root "scripts\ph_setup.py") get --root $Root --key tts.enabled) -eq "true")
$doTts = Decide $Tts "Install local Russian text-to-speech (Silero; downloads PyTorch + a 140 MB model; models are CC BY-NC, non-commercial use)?" $ttsWas $ttsWas
if ($doTts) {
    $tag = (& $VenvPy -I (Join-Path $Root "scripts\ph_setup.py") cuda-tag)
    $device = $TtsDevice
    if ($device -eq "auto") {
        if ($tag -ne "cpu" -and -not $NonInteractive) {
            $device = if (Decide "ask" "An NVIDIA GPU was found (wheel set $tag). Use CUDA PyTorch (about 2.5 GB) instead of the CPU build (about 200 MB)?" $true $false) { "cuda" } else { "cpu" }
        } else { $device = "cpu" }
    }
    if ($device -eq "cuda" -and $tag -eq "cpu") { Warn "No usable NVIDIA driver found: using the CPU build."; $device = "cpu" }
    $index = if ($device -eq "cuda") { "https://download.pytorch.org/whl/$tag" } else { "https://download.pytorch.org/whl/cpu" }
    $TtsVenv = Join-Path $Root "tts\venv"
    $TtsPy = Join-Path $TtsVenv "Scripts\python.exe"
    if (-not (Test-Path $TtsPy)) { Invoke-Tool $SysPy @("-m", "venv", $TtsVenv) }
    Invoke-Tool $TtsPy @("-m", "pip", "install", "--upgrade", "--progress-bar", "off", "pip")
    Say "   Installing PyTorch ($device) from $index - this is a big download ..."
    Invoke-Tool $TtsPy @("-m", "pip", "install", "--progress-bar", "off", "torch", "--index-url", $index)
    Invoke-Tool $TtsPy @("-m", "pip", "install", "--progress-bar", "off", "-r", (Join-Path $Root "tts\requirements-tts.txt"))
    $dataDir = Join-Path $Root "data\tts\models"
    $env:SILERO_MODEL_DIR = $dataDir
    try { Invoke-Tool $TtsPy @((Join-Path $Root "tts\silero_server.py"), "--download") } finally { Remove-Item Env:SILERO_MODEL_DIR -ErrorAction SilentlyContinue }
    $ttsCfg = @("init-config", "--root", $Root, "--tts", "on", "--tts-python", $TtsPy, "--tts-device", $(if ($device -eq "cuda") { "cuda" } else { "cpu" }))
    if ($TtsPort -gt 0) { $ttsCfg += @("--tts-port", [string]$TtsPort) }
    Invoke-Setup $ttsCfg
    Invoke-Setup (@("manifest") + $Manifest + @("--add", "created=tts\venv"))
    $tp = (& $VenvPy -I (Join-Path $Root "scripts\ph_setup.py") get --root $Root --key tts.port)
    if (-not (Test-Setup @("port-free", $tp))) { Warn "TTS port $tp already answers (another program?). Re-run with -TtsPort <free port> before starting, or the bundled server will not start." }
    Ok "Silero TTS installed ($device); it starts together with the other services"
} elseif ($Tts -eq "no" -or $freshCfg) {
    Invoke-Setup @("init-config", "--root", $Root, "--tts", "off")
    Ok "TTS is off: the web pages hide all read-aloud controls"
} else { Say "   not touched" }

# ------------------------------------------------------------------------------------------------ 9. launcher scripts, autostart, shortcuts
Step "Start scripts"
$OpenCmd = Join-Path $Root "scripts\PilothouseAI.cmd"
$StopCmd = Join-Path $Root "scripts\Stop-PilothouseAI.cmd"
$crlf = "`r`n"
[IO.File]::WriteAllText($OpenCmd, "@echo off$crlf" + "cd /d `"%~dp0..`"$crlf" + "`"venv\Scripts\python.exe`" run.py start$crlf" + "`"venv\Scripts\python.exe`" scripts\ph_setup.py open-ui --root .$crlf")
[IO.File]::WriteAllText($StopCmd, "@echo off$crlf" + "cd /d `"%~dp0..`"$crlf" + "`"venv\Scripts\python.exe`" run.py stop$crlf" + "pause$crlf")
Ok "scripts\PilothouseAI.cmd (start + open the page), scripts\Stop-PilothouseAI.cmd"

Step "Start at logon (optional)"
if (Decide $Autostart "Register a Task Scheduler task that starts PilothouseAI when you log on (current user, no admin rights)?" $false $false) {
    $tArgs = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", (Join-Path $Root "scripts\install-task.ps1"), "-TaskName", $TaskName, "-Config", (Join-Path $Root "config.toml"), "-Python", (Join-Path $Venv "Scripts\pythonw.exe"))
    if ($DryRunSystem) { $tArgs += "-DryRun" }
    Invoke-Tool "powershell.exe" $tArgs
    if (-not $DryRunSystem) { Invoke-Setup (@("manifest") + $Manifest + @("--set", "task=$TaskName")); Ok "task '$TaskName' registered" }
} else { Say "   skipped (you can run scripts\install-task.ps1 later)" }

Step "Shortcuts (optional)"
if (Decide $Shortcuts "Create a desktop shortcut and Start menu entries?" $false $false) {
    if ($ShortcutRoot) { $desk = Join-Path $ShortcutRoot "Desktop"; $prog = Join-Path $ShortcutRoot "Programs" }
    else { $desk = [Environment]::GetFolderPath("Desktop"); $prog = Join-Path ([Environment]::GetFolderPath("Programs")) "PilothouseAI" }
    if ($ShortcutRoot) { $prog = Join-Path $prog "PilothouseAI" }
    $wanted = @(
        @{ Path = (Join-Path $desk "PilothouseAI.lnk"); Target = $OpenCmd; Desc = "Start PilothouseAI and open the page" },
        @{ Path = (Join-Path $prog "PilothouseAI.lnk"); Target = $OpenCmd; Desc = "Start PilothouseAI and open the page" },
        @{ Path = (Join-Path $prog "Stop PilothouseAI.lnk"); Target = $StopCmd; Desc = "Stop the PilothouseAI services" })
    if ($DryRunSystem -and -not $ShortcutRoot) { foreach ($w in $wanted) { Say "   DRY RUN: would create $($w.Path) -> $($w.Target)" } }
    else {
        $sh = New-Object -ComObject WScript.Shell
        foreach ($w in $wanted) {
            New-Item -ItemType Directory -Force -Path (Split-Path $w.Path) | Out-Null
            $l = $sh.CreateShortcut($w.Path)
            $l.TargetPath = $w.Target; $l.WorkingDirectory = $Root; $l.Description = $w.Desc; $l.WindowStyle = 7
            $l.Save()
            Invoke-Setup (@("manifest") + $Manifest + @("--add", "shortcut=$($w.Path)"))
        }
        Ok "shortcuts created"
    }
} else { Say "   skipped" }

# ------------------------------------------------------------------------------------------------ 10. start
Step "Done"
$startNow = $Start
if (-not $Start -and -not $NonInteractive) { $startNow = Decide "ask" "Start PilothouseAI now?" $true $false }
if ($startNow) {
    Push-Location $Root
    try { & $VenvPy (Join-Path $Root "run.py") start } finally { Pop-Location }
}
Say ""
Say "Installed in:      $Root"
Say "Web page:          http://127.0.0.1:$($ports.web)/   (Claude sessions: /claude/live)"
Say "Settings:          $Root\config.toml      (secrets: $Root\.env, owner-only)"
Say "Data (chats etc.): $Root\data"
Say "Start / stop:      scripts\PilothouseAI.cmd / scripts\Stop-PilothouseAI.cmd   or   venv\Scripts\python run.py start|stop|status"
Say "Uninstall:         .\uninstall.ps1"
if ($shownPassword) {
    Say ""
    Write-Host "Generated web password (shown only now, only a hash is stored): $shownPassword" -ForegroundColor Yellow
}
