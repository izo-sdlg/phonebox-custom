# PhoneBox Custom Setup (Windows + Android Desk Panel)

Personalización avanzada, scripts de automatización y configuración para **[PhoneBox](https://github.com/ersinkoc/phonebox)** (Stream Deck / panel de escritorio en Android conectado por USB a Windows).

## Mejoras incluidas

- **Parches resilientes sin regexes frágiles (`pb_custom.js` + `patch_apk.py`):**
  - Solo modifica `assets/www/index.html` para cargar `pb_custom.css` y arrancar mediante `pb_custom.js`, que intercepta `W.html`, `W.media`, `W.clock`, `W.quotas` y `W.codexbar` en `registry.js` antes de cargar `main.js`. Sobrevive actualizaciones upstream de PhoneBox.
- **Letras sincronizadas / Karaoke pantalla completa (`lyrics_overlay.js` + `lyrics_bridge.py`):**
  - Al tocar la carátula del widget multimedia se abre una vista a pantalla completa con fondo difuminado, volumen vertical, barra buscable y karaoke palabra por palabra desde LRCLIB (con enriquecimiento opcional de Spotify Web API vía `setup_spotify_auth.py`).
- **Portadas automáticas de respaldo para streaming (`pb_media_art`):**
  - Cuando Windows SMTC no entrega miniatura (`artId == 0`, típico en **Disney+, Netflix, Prime Video, Max, Crunchyroll, Apple TV+, Paramount+, Star+, Stremio, Plex, VLC/mpv** o música sin carátula), `lyrics_bridge.py` resuelve automáticamente la portada sin API keys (IMDb Suggest + carátulas cuadradas 1:1 de iTunes TV + respaldo TVMaze/iTunes Music), con caché en disco, tinte ambiental automático y limpieza del título/subtítulo.
- **Detección dinámica de IA activa (`pb_active_ai`):**
  - Detecta por Win32 (sin subprocesos) qué herramienta de IA tienes abierta/enfocada (Antigravity, Codex/ChatGPT, Claude, Grok), muestra solo esa IA en la barra superior de inicio y enfoca automáticamente su tarjeta en `AI quotas` (manteniendo cambio manual por doble toque y diseño grande de 2 anillos para Antigravity).
- **Panel HTML de luces LED por BLE (`rhythm_light.py` + puente `phonebox.save`):**
  - Controlador 1-way BLE Advertising (`0x4C49`, protocolo `com.ftd.drgb3`) para encendido, color RGB, brillo, velocidad y modos clásicos/Symphony, con persistencia en `localStorage` a través del iframe sandboxed.
- **Reloj sincronizado con el PC + tinte neutral en portadas oscuras:**
  - Evita desfase del reloj interno del celular usando `agentClock()` y reemplaza el tinte verde azulado por defecto en carátulas monocromáticas/oscuras.
- **Auto-actualizador silencioso de APK parcheada (`auto_update_apk.py`):**
  - Tarea programada de Windows (`PhoneBoxCustomApkAutoUpdater`) que detecta nuevas versiones de PhoneBox, descarga la APK oficial si hace falta, aplica los parches, firma con `debug.keystore` e instala por `adb install -r` conservando datos locales.

## Estructura del repositorio

```text
phonebox-custom/
├── AGENTS.md                        # Reglas y contexto técnico del workspace
├── README.md                        # Esta guía
├── CHANGELOG.md                     # Historial de cambios y mejoras
├── .gitignore                       # Excluye binarios, APKs, cachés y config.json con tokens
├── config/
│   └── config.example.json          # Plantilla sanitizada de configuración (sin tokens ni serial)
└── scripts/
    ├── assets/
    │   ├── pb_custom.js             # Interceptores runtime para widgets de PhoneBox
    │   ├── lyrics_overlay.js        # Overlay pantalla completa de letras/karaoke
    │   └── lyrics_overlay.css       # Estilos del overlay de letras/karaoke
    ├── lyrics_bridge.py             # Servicio en segundo plano (letras, portadas streaming, IA activa)
    ├── install_lyrics_bridge.ps1    # Registra e inicia la tarea PhoneBoxLyricsBridge
    ├── rhythm_light.py              # Controlador BLE Advertising (0x4C49 / ILM) para luces LED
    ├── patch_apk.py                 # Inyecta assets personalizados en el APK oficial de PhoneBox
    ├── patch_agent_exe.py           # Parche CSS opcional de mismo tamaño en bytes para PhoneBoxAgent.exe
    ├── build_and_install_apk.ps1    # Parchea, firma (debug.keystore) e instala el APK por ADB
    ├── auto_update_apk.py           # Auto-parchea, firma e instala nuevas versiones de PhoneBox
    ├── install_auto_updater.ps1     # Registra o elimina la tarea PhoneBoxCustomApkAutoUpdater
    ├── setup_spotify_auth.py        # Asistente opcional OAuth 2.0 (PKCE) para Spotify Web API
    └── sync_from_live.ps1           # Respalda config local y regenera config.example.json sanitizado
```

## Requisitos e instalación rápida (Windows)

1. Instala **[PhoneBox](https://github.com/ersinkoc/phonebox)**, **Android Platform-Tools (`adb`)** y **Java 17+ / 21** (para firmar el APK).
2. Descarga [`uber-apk-signer-1.3.0.jar`](https://github.com/patrickfav/uber-apk-signer/releases) y colócalo en `tools\uber-apk-signer-1.3.0.jar`.
3. Crea el entorno virtual de Python en `%LOCALAPPDATA%\PhoneBox\venv` (solo necesita `winrt-*` si usas el controlador de luces BLE):
   ```powershell
   python -m venv "$env:LOCALAPPDATA\PhoneBox\venv"
   & "$env:LOCALAPPDATA\PhoneBox\venv\Scripts\pip.exe" install winrt-runtime winrt-Windows.Devices.Bluetooth.Advertisement winrt-Windows.Storage.Streams
   ```
4. Copia `config\config.example.json` a `%APPDATA%\PhoneBox\config.json` (ajustando `<YOUR_USER>`, tu serial ADB y dejando que PhoneBox genere tokens locales) o aplica tus páginas desde la interfaz web de PhoneBox (`http://127.0.0.1:8765`).
5. Parchea, firma e instala el APK en tu Android conectado por USB:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\scripts\build_and_install_apk.ps1 -SourceApk "$env:LOCALAPPDATA\PhoneBox\updates\PhoneBox-0.13.0.apk"
   ```
6. Activa los servicios en segundo plano:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\scripts\install_lyrics_bridge.ps1
   powershell -ExecutionPolicy Bypass -File .\scripts\install_auto_updater.ps1
   ```

## Regla importante al reiniciar `PhoneBoxAgent.exe`

**No inicies `PhoneBoxAgent.exe` desde terminales aisladas de agentes** (si no, las apps gráficas como Spotify, VS Code o el Explorador pueden abrirse ocultas). Ábrelo siempre desde **Menú Inicio** o `Win + R`:
```text
%LOCALAPPDATA%\PhoneBox\app\PhoneBoxAgent.exe
```

## Comandos de mantenimiento

- **Sincronizar respaldo local y plantilla pública sanitizada:**
  ```powershell
  .\scripts\sync_from_live.ps1
  ```
- **Probar el auto-actualizador sin instalar:**
  ```powershell
  & "$env:LOCALAPPDATA\PhoneBox\venv\Scripts\python.exe" .\scripts\auto_update_apk.py --dry-run --verbose
  ```
- **Desinstalar tareas programadas:** añade `-Uninstall` a `install_lyrics_bridge.ps1` o `install_auto_updater.ps1`.
