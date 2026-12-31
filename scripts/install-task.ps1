<#
Registers a Windows Task Scheduler task that runs `run.py supervise` (starts the services and restarts them if they die).
Nothing is registered unless you run this script; -DryRun shows the task without creating it. Remove with -Remove.

  scripts\install-task.ps1 -DryRun
  scripts\install-task.ps1                              at logon of the current user, window-less, runs only while logged on
  scripts\install-task.ps1 -User DOMAIN\someone         another account (you will be asked for its password with -Password, or use -RunLevel)
  scripts\install-task.ps1 -Trigger Boot -User me -Password (Read-Host -AsSecureString)   at boot, whether logged on or not
  scripts\install-task.ps1 -Remove

Logon types (-LogonType): Interactive (default; needs the user logged on), Password (stored credentials, runs when logged off),
S4U (no stored password, runs when logged off, but cannot reach network drives / use stored credentials). Pick what fits; none is assumed.
Needs no administrator rights for the current user and an at-logon trigger; a boot trigger or another user needs an elevated PowerShell.
#>
param(
    [string]$TaskName = "PilothouseAI",
    [string]$User = "$env:USERDOMAIN\$env:USERNAME",
    [System.Security.SecureString]$Password,
    [ValidateSet("Interactive", "Password", "S4U")][string]$LogonType = "Interactive",
    [ValidateSet("Logon", "Boot")][string]$Trigger = "Logon",
    [ValidateSet("Limited", "Highest")][string]$RunLevel = "Limited",
    [string]$Config = "",
    [string]$Python = "",
    [switch]$Remove,
    [switch]$DryRun
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if (-not $Config) { $Config = Join-Path $root "config.toml" }
if (-not $Python) { $Python = if (Test-Path "$root\venv\Scripts\pythonw.exe") { "$root\venv\Scripts\pythonw.exe" } else { (Get-Command pythonw.exe -ErrorAction Stop).Source } }

if ($Remove) {
    Write-Host "Removing task '$TaskName'"
    if (-not $DryRun) { Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false }
    exit 0
}
$arg = "`"$root\run.py`" supervise --config `"$Config`""
$action = New-ScheduledTaskAction -Execute $Python -Argument $arg -WorkingDirectory $root
$trig = if ($Trigger -eq "Boot") { New-ScheduledTaskTrigger -AtStartup } else { New-ScheduledTaskTrigger -AtLogOn -User $User }
$trig.Delay = "PT30S"
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $User -LogonType $LogonType -RunLevel $RunLevel
Write-Host "task      : $TaskName"
Write-Host "user      : $User ($LogonType, $RunLevel)"
Write-Host "trigger   : $Trigger"
Write-Host "command   : $Python $arg"
if ($DryRun) { Write-Host "DRY RUN: nothing registered."; exit 0 }
if ($LogonType -eq "Password") {
    if (-not $Password) { throw "-LogonType Password needs -Password (SecureString)" }
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Password)
    try {
        $plain = [Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr)
        Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trig -Settings $settings -User $User -Password $plain -RunLevel $RunLevel | Out-Null
    } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr); $plain = $null }
} else {
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trig -Settings $settings -Principal $principal | Out-Null
}
Write-Host "Registered. Start it now with: Start-ScheduledTask -TaskName '$TaskName'"
