$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$liveConfig = Join-Path $env:APPDATA "PhoneBox\config.json"
$liveLight = Join-Path $env:LOCALAPPDATA "PhoneBox\scripts\rhythm_light.py"
$localConfigDest = Join-Path $root "config\config.json"
$exampleConfigDest = Join-Path $root "config\config.example.json"

New-Item -ItemType Directory -Force -Path (Join-Path $root "config") | Out-Null

# 1. Local full backup (gitignored)
Copy-Item $liveConfig $localConfigDest -Force

# 2. Public sanitized template (safe for GitHub: strips local tokens, serials, and Windows username)
$py = Join-Path $env:LOCALAPPDATA "PhoneBox\venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }
& $py -c @"
import json, os, re
from pathlib import Path

src = Path(r'''$liveConfig''')
dst = Path(r'''$exampleConfigDest''')
data = json.loads(src.read_text(encoding='utf-8'))

if isinstance(data.get('lan'), dict):
    if data['lan'].get('token'):
        data['lan']['token'] = 'CHANGE_ME_LOCAL_LAN_TOKEN'
    if data['lan'].get('webhookToken'):
        data['lan']['webhookToken'] = 'CHANGE_ME_LOCAL_WEBHOOK_TOKEN'

if data.get('deviceSerial'):
    data['deviceSerial'] = 'YOUR_ADB_DEVICE_SERIAL'
if isinstance(data.get('trustedUsbSerials'), list):
    data['trustedUsbSerials'] = []
if isinstance(data.get('ignoredDeviceSerials'), list):
    data['ignoredDeviceSerials'] = []

user = os.environ.get('USERNAME', '')
text = json.dumps(data, indent=2, ensure_ascii=False)
if user:
    text = re.sub(r'C:\\\\Users\\\\' + re.escape(user), r'C:\\\\Users\\\\<YOUR_USER>', text, flags=re.I)

dst.write_text(text + '\n', encoding='utf-8')
"@
if ($LASTEXITCODE -ne 0) { throw "Failed to generate sanitized config.example.json" }

# 3. Sync live BLE lights controller
if (Test-Path $liveLight) {
    Copy-Item $liveLight (Join-Path $root "scripts\rhythm_light.py") -Force
}

Write-Host "Synced live config.json (local), sanitized config.example.json (public), and rhythm_light.py into $root"
