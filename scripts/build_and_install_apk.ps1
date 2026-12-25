param(
    [Parameter(Mandatory = $true)]
    [string]$SourceApk,
    [string]$Serial = "",
    [switch]$SkipInstall
)

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $env:LOCALAPPDATA "PhoneBox\venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }

$javaCmd = Get-Command java -ErrorAction SilentlyContinue
$java = if ($javaCmd) { $javaCmd.Source } else {
    (Get-ChildItem "C:\Program Files\Eclipse Adoptium\jdk-*\bin\java.exe" -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | Select-Object -First 1).FullName
}
if (-not $java -or -not (Test-Path $java)) { throw "java.exe not found. Install Java 17+ / Adoptium JDK." }

$signer = Join-Path $root "tools\uber-apk-signer-1.3.0.jar"
if (-not (Test-Path $signer)) { throw "APK signer not found at $signer (download uber-apk-signer-1.3.0.jar into tools\)." }

$adbCmd = Get-Command adb -ErrorAction SilentlyContinue
$adb = if ($adbCmd) { $adbCmd.Source } else {
    (Get-ChildItem (Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages\Google.PlatformTools*\platform-tools\adb.exe") -ErrorAction SilentlyContinue | Select-Object -First 1).FullName
}

if (-not $Serial) {
    $cfgPath = Join-Path $env:APPDATA "PhoneBox\config.json"
    if (Test-Path $cfgPath) {
        try {
            $cfg = Get-Content $cfgPath -Raw | ConvertFrom-Json
            if ($cfg.deviceSerial) { $Serial = [string]$cfg.deviceSerial }
        } catch {}
    }
}
if (-not $Serial -and $adb -and (Test-Path $adb)) {
    $devLine = (& $adb devices | Select-String "\tdevice$" | Select-Object -First 1)
    if ($devLine) { $Serial = ($devLine.Line -split "\s+")[0] }
}

if (-not (Test-Path $SourceApk)) { throw "Source APK not found: $SourceApk" }

$baseName = [System.IO.Path]::GetFileNameWithoutExtension($SourceApk)
$buildDir = Join-Path $root "build"
$signedDir = Join-Path $buildDir "signed"
New-Item -ItemType Directory -Force -Path $signedDir | Out-Null
Remove-Item "$signedDir\*" -Force -ErrorAction SilentlyContinue

$unsignedApk = Join-Path $buildDir "$baseName-patched.apk"

& $py (Join-Path $PSScriptRoot "patch_apk.py") --src $SourceApk --out $unsignedApk
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& $java -jar $signer --apks $unsignedApk --out $signedDir
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$signedApk = (Get-ChildItem $signedDir -Filter "*-aligned-debugSigned.apk" | Select-Object -First 1).FullName
$destApk = Join-Path (Join-Path $env:LOCALAPPDATA "PhoneBox") "$baseName-custom.apk"
Copy-Item -Path $signedApk -Destination $destApk -Force
Write-Host "Custom signed APK saved to: $destApk"

if (-not $SkipInstall) {
    if (-not $adb -or -not (Test-Path $adb)) { throw "adb.exe not found. Install Android Platform-Tools." }
    if (-not $Serial) { throw "No ADB device serial found. Pass -Serial <id> or connect the phone." }
    & $adb -s $Serial install -r $destApk
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    & $adb -s $Serial shell am force-stop net.oxog.phonebox.deskpanel
    Start-Sleep -Milliseconds 600
    & $adb -s $Serial shell monkey -p net.oxog.phonebox.deskpanel -c android.intent.category.LAUNCHER 1 | Out-Null
    Write-Host "Installed and relaunched PhoneBox on $Serial."
}
