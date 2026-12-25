# Changelog — PhoneBox Custom Setup

## 2026-12-25
- **Barra de progreso y tiempo en vivo para streaming con `durMs == 0` (Disney+, etc.):**
  - Añadida resolución automática de duración típica sin comerciales (`estDurMs`) en `scripts/lyrics_bridge.py` (Cinemeta por IMDb ID + respaldo de episodios iTunes y TVMaze, con actualización automática de caché v2).
  - Extendido `W.media` en `scripts/assets/pb_custom.js` y `scripts/assets/lyrics_overlay.js` para mostrar el minuto/segundo real en vivo (`mediaPosMs`) y hacer avanzar la barra con `~MM:SS` cuando el navegador no reporta duración total (`durMs == 0`).

## 2026-12-24
- **Portadas automáticas de respaldo para streaming y reproductores sin miniatura (`pb_media_art`):**
  - Añadido resolvedor inteligente en `scripts/lyrics_bridge.py` (`PhoneBoxLyricsBridge`) para cuando Windows SMTC reporta `artId == 0` (p. ej. Disney+, Netflix, Prime Video, Max, Crunchyroll, Apple TV+, Paramount+, Star+, Stremio, Plex, VLC/mpv o música sin carátula).
  - Usa búsqueda híbrida gratuita sin API keys (IMDb Suggest para títulos en español/inglés y tipo serie/película + iTunes TV para carátulas cuadradas 1:1 nativas + respaldo de póster IMDb/TVMaze e iTunes Music), con caché en disco (`%APPDATA%\PhoneBox\media_art_cache\`) y re-sincronización automática si `PhoneBoxAgent` se reinicia.
  - Extendido `W.media` en `scripts/assets/pb_custom.js`, `scripts/assets/lyrics_overlay.js` y `scripts/patch_apk.py` para mostrar la portada de respaldo desde `D.push.pb_media_art`, aplicar el tinte ambiental automático, encuadrar pósters verticales (`.pb-poster-art`) y limpiar el título/subtítulo (p. ej. `Modern Family` / `Disney+ · 2009`).
  - Recompilado, firmado con `debug.keystore` e instalado `PhoneBox-0.13.0-custom.apk` en el Motorola; verificado en vivo con *Modern Family* en Disney+.
- **Publicación y portabilidad del repositorio (`phonebox-custom`):**
  - Portabilizados `scripts/auto_update_apk.py`, `scripts/build_and_install_apk.ps1`, `scripts/install_auto_updater.ps1`, `scripts/patch_agent_exe.py` y `scripts/sync_from_live.ps1` con detección automática de `LOCALAPPDATA`, `APPDATA`, `adb.exe`, `java.exe` y serial ADB.
  - Añadida generación automática de plantilla pública sanitizada `config/config.example.json` (sin tokens locales ni serial ADB).

## 2026-12-19
- **Actualización a `v0.11.8` + arquitectura de parches sin regexes frágiles (`pb_custom.js`):**
  - Eliminados los 15 parches regex sobre `style.css`, `main.js`, `widgets/basic.js` y `widgets/pc.js` (que se rompían cuando upstream refactorizaba `W.html`, `W.media`, etc., como ocurrió en `0.11.8` con `W.html load listener`).
  - Creado `scripts/assets/pb_custom.js`: un módulo ES autónomo cargado desde `index.html` que intercepta `W.html`, `W.media`, `W.clock`, `W.quotas` y `W.codexbar` en `registry.js` antes de importar dinámicamente `./main.js`, y normaliza `D.quotas` + endurece `lyrics_overlay.js` con imports de namespace seguros (`import * as M from './main.js'`).
  - `scripts/patch_apk.py` ahora solo inyecta `<link href="pb_custom.css">` y cambia `main.js` → `pb_custom.js` en `index.html` (probado con éxito en `0.11.3`, `0.11.5`, `0.11.6`, `0.11.7` y `0.11.8`).
  - Endurecido `scripts/auto_update_apk.py` y tarea programada `PhoneBoxCustomApkAutoUpdater` (cada 5 min): descarga directa de respaldo desde GitHub Releases si el agente aún no descargó el APK, reintento automático ante errores transitorios de ADB/USB/red, hash combinado de todos los assets, rotación de log y limpieza de APKs antiguos.
  - Compilado, firmado con `debug.keystore` e instalado `PhoneBox-0.11.8-custom.apk` (`versionCode=83`) en el Motorola; verificadas las pantallas Home, AI Quotas y Luces.

## 2026-12-08
- **Indicador dinámico de IA activa en Home y AI Quotas (`v0.10.20`):**
  - Añadido `ActiveAiTracker` (Win32 puro sin subprocesos) en `scripts/lyrics_bridge.py` (`PhoneBoxLyricsBridge`), que detecta apps visibles de escritorio (`Antigravity.exe`, `Codex.exe`/`ChatGPT.exe`, `Claude.exe`), CLIs interactivos (`agy`, `codex`, `claude`, ignorando procesos hijos de `PhoneBoxAgent.exe`) y pestañas activas de navegador (excluyendo YouTube), empujando la IA más recientemente enfocada a `/api/push/pb_active_ai`.
  - Parcheado `assets/www/main.js` (`renderStatus`) y `assets/www/widgets/basic.js` (`W.clock`, `W.quotas`) en `scripts/patch_apk.py` para mostrar en la pantalla de inicio **solo** la IA con la que estás trabajando en el momento (ocultando Codex cuando no lo usas, y sin mostrar ninguna si no hay IAs abiertas), además de auto-enfocar esa IA en la página `AI quotas` manteniendo el doble toque manual.
  - Compilado, firmado con `debug.keystore` e instalado `PhoneBox-0.10.20-custom.apk` en el Motorola.

## 2026-12-01
- **Parches resilientes (`patch_apk.py`) y actualización automática a `v0.10.6`:** reescrito `scripts/patch_apk.py` con expresiones regulares quirúrgicas (tolerantes a nuevos parámetros como `W.html.create(box, { o, page })` en `0.10.6` y cambios de formato en `style.css`/`basic.js`), y ejecutado `auto_update_apk.py` para instalar `PhoneBox-0.10.6-custom.apk` en el Motorola.

## 2026-11-30
- **Auto-actualizador silencioso de APK custom:** creados `scripts/auto_update_apk.py` y `scripts/install_auto_updater.ps1`, y registrada la tarea programada de Windows `PhoneBoxCustomApkAutoUpdater` (al iniciar sesión y cada 10 min vía `pythonw.exe` sin ventanas) para parchear, firmar con `debug.keystore` e instalar automáticamente futuras versiones descargadas por PhoneBox.
- **Actualización del APK custom a `v0.10.4`:** parcheado, firmado con `debug.keystore` e instalado `PhoneBox-0.10.4-custom.apk` en el Motorola (`versionCode=58`, conservando datos y `localStorage`), eliminando el aviso **"0.10.4 disponible"** y los reintentos fallidos en `agent.log`.
- **Workspace permanente creado** con `AGENTS.md`, `README.md`, snapshots de `config.json` y `rhythm_light.py`, scripts reutilizables de parcheo y `tools\uber-apk-signer-1.3.0.jar`.
- **Cuotas en vivo de Codex:** activado `codexBar.codexLiveQuota = true` para leer cuotas en vivo desde `codex-app-server` en lugar de archivos `rollout-*.jsonl` antiguos.
- **Auto-actualización del agente de PC:** el agente de Windows se actualizó automáticamente a `v0.10.4` (`updates.auto = true`).

## 2026-11-29
- **Antigravity CLI (`agy v1.5.20`):** instalado en `%LOCALAPPDATA%\agy\bin\agy.exe`, agregado a `PATH` y autenticado tanto en Windows Credential Manager (`gemini:antigravity`) como en almacenamiento de archivo (modo SSH) para que PhoneBox lea cuotas de Antigravity.
- **Widget AI Quotas (APK custom):**
  - Antigravity oculta los anillos de `Claude/GPT` y adopta el diseño grande de 2 anillos + `% left` verde de Codex, conservando su color celeste (`#38bdf8`) e ícono (`✦`).
  - Mantiene filtrado de IAs sin sesión/datos y cambio por doble toque (`Codex ↔ Antigravity`).
- **Página Luces (`lights-panel`):**
  - Arranque por defecto en `Apagadas` (`OFF`) en vez de `Encendidas`.
  - Puente `phonebox.save` / `saved` en `assets/www/widgets/pc.js` para persistir estado ON/OFF, color, brillo y velocidad en `localStorage` del panel del celular.
  - Sliders de brillo/velocidad ya no cambian visualmente a `Encendidas` cuando las luces están apagadas.
- **Actualización a PhoneBox `v0.10.2`:** todos los parches re-aplicados a `PhoneBox-0.10.2-custom.apk` y `PhoneBoxAgent.exe`.
- **Reloj sincronizado con PC:** parcheado `W.clock` en `assets/www/widgets/basic.js` para usar `new Date(agentClock())` y evitar desfase cuando el reloj interno del Motorola se adelanta sin Wi-Fi/SIM.
- **Base inicial (`v0.10.1`):** instalación de PhoneBox + ADB, control BLE de luces (`rhythm_light.py` + `venv` Python 3.14.7), parche CSS para ocultar nota musical (`♪`) sobre portadas y atajos de escritorio.
