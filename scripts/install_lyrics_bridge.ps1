param(
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"
$TaskName = "PhoneBoxLyricsBridge"
$LiveScriptsDir = Join-Path $env:LOCALAPPDATA "PhoneBox\scripts"
$LiveScript = Join-Path $LiveScriptsDir "lyrics_bridge.py"
$SourceScript = Join-Path $PSScriptRoot "lyrics_bridge.py"
$PythonW = Join-Path $env:LOCALAPPDATA "PhoneBox\venv\Scripts\pythonw.exe"
$PidFile = Join-Path $env:LOCALAPPDATA "PhoneBox\lyrics_bridge.pid"

# Stop existing bridge process cleanly if running
if (Test-Path $PidFile) {
    $oldPid = (Get-Content $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
    if ($oldPid -match '^\d+$') {
        $proc = Get-Process -Id ([int]$oldPid) -ErrorAction SilentlyContinue
        if ($proc -and $proc.ProcessName -like 'python*') {
            Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
            Start-Sleep -Milliseconds 400
        }
    }
}

if ($Uninstall) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Removed scheduled task $TaskName and stopped running bridge."
    exit 0
}

if (-not (Test-Path $PythonW)) {
    throw "PhoneBox pythonw.exe not found at $PythonW"
}

New-Item -ItemType Directory -Path $LiveScriptsDir -Force | Out-Null
Copy-Item -Path $SourceScript -Destination $LiveScript -Force
Write-Host "Copied lyrics_bridge.py to $LiveScript"

$action = New-ScheduledTaskAction -Execute $PythonW -Argument "`"$LiveScript`"" -WorkingDirectory $LiveScriptsDir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Days 365) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Description "PhoneBox Hybrid Karaoke Lyrics & Spotify Bridge" -Force | Out-Null
Write-Host "Registered Windows Scheduled Task: $TaskName"

Start-ScheduledTask -TaskName $TaskName
Start-Sleep -Seconds 2
if (Test-Path $PidFile) {
    Write-Host "Bridge started (PID $(Get-Content $PidFile))"
} else {
    Write-Host "Task started; check %LOCALAPPDATA%\PhoneBox\lyrics_bridge.log"
}
