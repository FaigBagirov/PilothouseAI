<#
Registers (or removes) the `interface` MCP server at USER scope of a Claude profile, so sessions running in the desktop APP get the same
tools as console sessions (list_sessions, send_message, read_session, set_group, rename_session).
The caller id comes from the env var CLAUDE_CODE_SESSION_ID that Claude Code passes to every stdio MCP server (the bridge maps it to the local id).

  install_iface_mcp.ps1 -DryRun                       show what would be done, change nothing
  install_iface_mcp.ps1                               register in the default profile (~\.claude.json)
  install_iface_mcp.ps1 -ConfigDir $env:USERPROFILE\.claude-acc\B   register in an account profile (CLAUDE_CONFIG_DIR)
  install_iface_mcp.ps1 -Remove                       remove it again
Run it once per profile (default + every folder in ~\.claude-acc). Restart the app / the sessions afterwards: MCP servers load at session start.
Needs the bridge to run (the server talks to it on 127.0.0.1) and reads the bridge token from -TokenFile (never printed).
#>
param(
    [string]$ConfigDir = "",
    [string]$ClaudeExe = "$env:USERPROFILE\.local\bin\claude.exe",
    [string]$Python = (Get-Command python -ErrorAction SilentlyContinue).Source,
    [string]$Script = (Join-Path $PSScriptRoot "iface_mcp.py"),
    [string]$Url = "http://127.0.0.1:8786",
    [string]$TokenFile = (Join-Path ($(if ($env:BRIDGE_DIR) { $env:BRIDGE_DIR } else { Join-Path $env:USERPROFILE ".pilothouseai\bridge" })) "state\bridge_token.key"),
    [string]$MetaFile = (Join-Path ($(if ($env:WEB_SIMPLE_DATA_DIR) { $env:WEB_SIMPLE_DATA_DIR } else { Join-Path (Split-Path $PSScriptRoot) "web" })) "claude_meta.json"),
    [string]$Name = "interface",
    [switch]$Remove,
    [switch]$DryRun
)
$ErrorActionPreference = "Stop"
if (-not (Test-Path $ClaudeExe)) { throw "claude.exe not found: $ClaudeExe" }
if (-not $Remove -and -not (Test-Path $Script) -and -not $DryRun) { throw "iface_mcp.py not found: $Script" }
$profileText = if ($ConfigDir) { $ConfigDir } else { "default (~\.claude.json)" }

if ($Remove) {
    $cliArgs = @("mcp", "remove", $Name, "--scope", "user")
} else {
    $cliArgs = @("mcp", "add", "--scope", "user", $Name,
        "-e", "IFACE_URL=$Url", "-e", "IFACE_TOKEN_FILE=$TokenFile", "-e", "IFACE_META_FILE=$MetaFile",
        "--", $Python, $Script)
}
Write-Host "profile : $profileText"
Write-Host "command : claude $($cliArgs -join ' ')"
if ($DryRun) { Write-Host "DRY RUN: nothing changed."; exit 0 }

$old = $env:CLAUDE_CONFIG_DIR
try {
    if ($ConfigDir) { $env:CLAUDE_CONFIG_DIR = $ConfigDir } else { Remove-Item Env:CLAUDE_CONFIG_DIR -ErrorAction SilentlyContinue }
    & $ClaudeExe @cliArgs
    if ($LASTEXITCODE -ne 0) { throw "claude exited with code $LASTEXITCODE" }
} finally {
    if ($null -ne $old) { $env:CLAUDE_CONFIG_DIR = $old } else { Remove-Item Env:CLAUDE_CONFIG_DIR -ErrorAction SilentlyContinue }
}
Write-Host "OK. Restart the app (or the sessions) so they load the server."
