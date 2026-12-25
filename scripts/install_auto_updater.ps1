param(
    [switch]$Uninstall,
    [int]$IntervalMinutes = 5
)

$ErrorActionPreference = "Stop"

$taskName = "PhoneBoxCustomApkAutoUpdater"

if ($Uninstall) {
    if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
        Write-Host "Removed scheduled task: $taskName"
    } else {
        Write-Host "Scheduled task not found: $taskName"
    }
    exit 0
}

$pythonw = Join-Path $env:LOCALAPPDATA "PhoneBox\venv\Scripts\pythonw.exe"
$script = Join-Path $PSScriptRoot "auto_update_apk.py"

if (-not (Test-Path $pythonw)) { throw "pythonw.exe not found: $pythonw" }
if (-not (Test-Path $script)) { throw "auto_update_apk.py not found: $script" }

$action = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$script`""

$triggerLogon = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$triggerLogon.Delay = "PT1M"

$triggerRepeat = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes $IntervalMinutes)

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 5)

$principal = New-ScheduledTaskPrincipal `
    -UserId $env:USERNAME `
    -LogonType Interactive `
    -RunLevel Limited

Register-ScheduledTask `
    -TaskName $taskName `
    -Description "Automatically patches, signs (debug.keystore), and installs new PhoneBox Android APK updates over ADB." `
    -Action $action `
    -Trigger @($triggerLogon, $triggerRepeat) `
    -Settings $settings `
    -Principal $principal `
    -Force | Out-Null

Write-Host "Registered scheduled task '$taskName' (at logon + every $IntervalMinutes minutes, silent via pythonw.exe)."
