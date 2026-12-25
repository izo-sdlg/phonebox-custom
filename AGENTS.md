# PhoneBox Custom Setup — Agent Instructions

This workspace documents and manages the user's custom **PhoneBox** Stream Deck setup on Windows + Android (**Motorola One Fusion**, ADB serial stored in `%APPDATA%\PhoneBox\config.json` / `adb devices`).

## Critical Rules (DO NOT BREAK)

1. **NEVER launch `PhoneBoxAgent.exe` from an agent/isolated terminal.**
   - Launching `PhoneBoxAgent.exe` from an isolated terminal causes GUI shortcuts (Spotify, VS Code, Explorer) to spawn hidden/broken and hang Spotify.
   - If `PhoneBoxAgent.exe` must be restarted, stop it cleanly if needed and ask the user to launch it from **Start Menu** or `Win + R` (`%LOCALAPPDATA%\PhoneBox\app\PhoneBoxAgent.exe`).
2. **Always sign custom APKs with the existing debug keystore** (`%USERPROFILE%\.android\debug.keystore` via `tools\uber-apk-signer-1.3.0.jar`) and install with `adb -s <SERIAL> install -r` so existing app data and `localStorage` (such as Luces state) are preserved.
3. **Update live settings via the PhoneBox HTTP API**, not by editing `config.json` blindly while the agent is running:
   - Read: `GET http://127.0.0.1:8765/api/settings` (capture header `X-Config-Version`)
   - Write: `PUT http://127.0.0.1:8765/api/settings` with `Content-Type: application/json` and `X-Config-Version: <version>`
   - After modifying live config or `rhythm_light.py`, run `scripts\sync_from_live.ps1` to refresh local `config\config.json` (gitignored) and public sanitized `config\config.example.json`.
4. **Never lose existing customizations** when upgrading PhoneBox to a newer release. Always verify and re-apply every patch listed below.
5. **Never commit secrets/tokens to Git:** keep `config/config.json` ignored in `.gitignore`; only commit sanitized `config/config.example.json` (no LAN/webhook tokens, no personal ADB serials or hardcoded usernames).

## Live Paths & Environment

- **PhoneBox Agent (Windows):** `%LOCALAPPDATA%\PhoneBox\app\PhoneBoxAgent.exe` (`http://127.0.0.1:8765`)
- **Startup shortcut:** `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\PhoneBox.lnk`
- **Live config & backup:** `%APPDATA%\PhoneBox\config.json` (`config.backup.json`)
- **BLE lights script (live):** `%LOCALAPPDATA%\PhoneBox\scripts\rhythm_light.py`
- **BLE lights state file:** `%APPDATA%\PhoneBox\rhythm_light_state.json`
- **Isolated Python venv (3.14 + `winrt-*`):** `%LOCALAPPDATA%\PhoneBox\venv\Scripts\python.exe` (`pythonw.exe` used by PhoneBox shortcuts)
- **ADB:** Auto-detected via `PATH` or `%LOCALAPPDATA%\Microsoft\WinGet\Packages\Google.PlatformTools*\platform-tools\adb.exe`
- **Android device:** Motorola One Fusion (IPS LCD), package `net.oxog.phonebox.deskpanel`, ADB serial auto-resolved from `%APPDATA%\PhoneBox\config.json` or `adb devices`
- **Java 21 (for APK signing):** Auto-detected via `PATH` or `C:\Program Files\Eclipse Adoptium\jdk-*\bin\java.exe`
- **APK Signer (local, gitignored):** `tools\uber-apk-signer-1.3.0.jar` (uses `%USERPROFILE%\.android\debug.keystore`)
- **Antigravity CLI (`agy`):** `%LOCALAPPDATA%\agy\bin\agy.exe` (in User `PATH`, authenticated in Windows Credential Manager `gemini:antigravity` + file-based SSH token)

## Active Customizations to Always Preserve

### 1. Custom Android APK Patches (`scripts/patch_apk.py` + `scripts/assets/pb_custom.js`)
Zero upstream JS/CSS regex patching! `patch_apk.py` **only** injects `<link rel="stylesheet" href="pb_custom.css">` and swaps `<script type="module" src="main.js">` → `<script type="module" src="pb_custom.js">` inside `assets/www/index.html`, then bundles three self-contained assets:
1. **`assets/www/pb_custom.css`:** Hides `.art-ph` (`♪`) once album art loads (`.art-wrap img.on + .art-ph { opacity: 0; pointer-events: none; }`) + fullscreen lyrics/karaoke overlay CSS (`scripts/assets/lyrics_overlay.css`).
2. **`assets/www/pb_custom.js`:** Installs `Object.defineProperty` interceptors on `registry.js`'s `W` object **before** dynamically importing `./main.js` (so every widget wraps on first render with zero upstream code edits, immune to upstream refactors across releases):
   - **`D.quotas` normalizer:** Filters out empty/error-only providers (`p.limits?.length > 0 || !p.error`), strips `Claude/GPT` buckets from `antigravity` (giving it the 2-ring Gemini layout + Gemini 5h status bar bucket), and preserves active provider ordering across 30s polls.
   - **`W.clock` wrapper:** Subscribes to `'push'`, syncs displayed time/date to PC's `agentClock()` (preventing Motorola RTC drift), and filters `.status` `.qm` badges strictly to `D.push.pb_active_ai.data.active`.
   - **`W.quotas` / `W.codexbar` wrapper:** Subscribes to `'push'`, auto-focuses `pb_active_ai.active` silently (without vibration), preserves `pageSize: 1` paging even when `rotate: false` (without auto-rotating), enforces **double-tap** (`380ms` window) via capture-phase click listener, and adds the green `{n}% left` line to Antigravity cards.
   - **`W.media` wrapper:** Subscribes to `'push'`, hooks `.art-wrap` click to open the fullscreen lyrics/karaoke overlay, syncs the overlay on updates, applies fallback cover art + clean title/subtitle from `D.push.pb_media_art` whenever Windows SMTC reports `artId === 0` (e.g., Disney+, Netflix, Prime Video, Max, Crunchyroll, local video players, or art-less music apps) with automatic ambient tinting and poster framing (`.pb-poster-art`), renders live elapsed time and advancing progress bar (using typical ad-free runtime `estDurMs` from Cinemeta/iTunes/TVMaze when SMTC reports `durMs === 0` with live `posMs`), and overrides dark/monochrome album cover tint (`< 10` saturated pixels) with a neutral charcoal/silver/white ambient tone instead of bright teal `DEFAULT_AMBIENT`.
   - **`W.html` wrapper:** Prepends a tiny `phonebox.save(v)` `<script>` shim to inline `o.html` and bridges `pb.html.<widgetId>` to/from parent `localStorage` via `load` + `postMessage` (`saved` event), bypassing `sandbox="allow-scripts"` with zero edits to `widgets/pc.js`.
3. **`assets/www/lyrics_overlay.js`:** Fullscreen lyrics & karaoke overlay using safe namespace imports (`import * as M from './main.js'`), also using `pb_media_art` fallback artwork/titles when `artId === 0`.
4. **Background Bridge (`scripts/lyrics_bridge.py` → `%LOCALAPPDATA%\PhoneBox\scripts\lyrics_bridge.py`, Scheduled Task `PhoneBoxLyricsBridge`):**
   - Pushes synced/karaoke lyrics (`pb_lyrics`), Spotify HD art (`pb_lyrics_art`), active AI window/CLI focus (`pb_active_ai`), and automatic fallback media covers (`pb_media_art`, cached in `%APPDATA%\PhoneBox\media_art_cache\`, combining IMDb Suggest + iTunes square TV/music art + TVMaze fallback when SMTC `artId == 0`).
   - Redeploy/restart via: `powershell -ExecutionPolicy Bypass -File .\scripts\install_lyrics_bridge.ps1`.

### 2. `PhoneBoxAgent.exe` Patch (`scripts/patch_agent_exe.py`)
- Exact byte-length-preserving CSS patch inside the embedded `style.css` of `PhoneBoxAgent.exe` to hide `.art-ph` (`♪`) on loaded album art in the PC web preview.
- Note: While `updates.auto` is `true` in `config.json`, PhoneBoxAgent auto-updates itself on PC (overwriting this PC-preview CSS patch until re-applied).

### 3. Live Configuration Highlights (`config.json`)
- **AI Quotas:** `codexBar.codexLiveQuota: true` (reads live Codex quotas via `codex-app-server` instead of stale `rollout-*.jsonl` files); Antigravity read via `agy -p /usage --output-format json`.
- **Luces page (`id: "lights"`, `lights-panel`):** Custom HTML control panel for **Rhythm light control (`com.ftd.drgb3`)** over 1-way BLE Advertising (`0x4C49`, network `ILM`), calling shortcuts `light-power`, `light-rgb`, `light-brightness`, `light-mode`. Starts `Apagadas` by default and persists ON/OFF, color, brightness, speed, and active mode via `phonebox.save` / `phonebox.on('saved', ...)`.
- **Night Mode:** Intentionally kept enabled (`00:30`–`07:30`, `brightness: 0.02`).
- **Sessions:** `antigravity.sessions` is currently `false` (opt-in); Codex Desktop's newer SQLite threads do not write `~/.codex/sessions/rollout-*.jsonl`.

## Common Workflows

- **Automatic APK updates (Windows Scheduled Task `PhoneBoxCustomApkAutoUpdater`):**
  - Runs `scripts\auto_update_apk.py` silently via `pythonw.exe` at user logon (+1m) and every **5 minutes**.
  - Detects newer PhoneBox versions via `/api/update`, `/api/info`, or local `%LOCALAPPDATA%\PhoneBox\updates\PhoneBox-X.Y.Z.apk`; if the official APK hasn't been downloaded locally yet, fetches it directly from GitHub Releases (`ersinkoc/phonebox`).
  - Runs `patch_apk.py`, signs with `debug.keystore`, installs via `adb -s <SERIAL> install -r`, relaunches the app, triggers `/api/update/check`, and prunes old custom/patched APKs (keeps latest 3). Never stops or launches `PhoneBoxAgent.exe`.
  - Transient errors (ADB/USB/network) are automatically retried on subsequent ticks instead of blacklisting the version; deterministic patch errors pause only until `patch_sources_hash()` changes.
  - Log & state: `%LOCALAPPDATA%\PhoneBox\auto_update_apk.log` and `%LOCALAPPDATA%\PhoneBox\auto_update_state.json`.
  - Re-register or remove task: `powershell -ExecutionPolicy Bypass -File .\scripts\install_auto_updater.ps1` (add `-Uninstall` to remove).
- **Backup live config & scripts into workspace:**
  `.\scripts\sync_from_live.ps1`
- **Patch, sign, and install a new PhoneBox APK version manually (e.g. `0.13.0`):**
  `powershell -ExecutionPolicy Bypass -File .\scripts\build_and_install_apk.ps1 -SourceApk "$env:LOCALAPPDATA\PhoneBox\updates\PhoneBox-0.13.0.apk"`
- **Re-apply PC preview CSS patch to `PhoneBoxAgent.exe`:**
  Stop `PhoneBoxAgent` first, run `patch_agent_exe.py`, then ask the user to reopen `PhoneBoxAgent.exe` from Start Menu / `Win + R`.
