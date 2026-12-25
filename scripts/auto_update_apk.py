"""Silently auto-patch, sign, and install PhoneBox Android APK updates.

Designed to run via Windows Task Scheduler using pythonw.exe (no console window).
Never stops or launches PhoneBoxAgent.exe.

Reliability guarantees:
- Patches via `patch_apk.py` (index.html + self-contained pb_custom.js/css, no brittle regexes).
- If PhoneBoxAgent hasn't downloaded the official APK yet, downloads it directly from GitHub Releases.
- Retries transient errors (ADB, USB, network, timeout) automatically on subsequent ticks instead
  of permanently blacklisting the version.
- Tracks combined hash of patch_apk.py + all bundled assets so any fix automatically re-triggers.
- Cleans up old build/custom APKs (keeps latest 3) and caps log size.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path

# Ensure sibling scripts (patch_apk.py) are importable regardless of CWD
SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from patch_apk import patch_apk, patch_sources_hash  # noqa: E402

PHONEBOX_LOCAL = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "PhoneBox"
PHONEBOX_ROAMING = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "PhoneBox"
UPDATES_DIR = PHONEBOX_LOCAL / "updates"
LOG_PATH = PHONEBOX_LOCAL / "auto_update_apk.log"
STATE_PATH = PHONEBOX_LOCAL / "auto_update_state.json"
LOCK_PATH = PHONEBOX_LOCAL / "auto_update_apk.lock"

AGENT_BASE_URL = "http://127.0.0.1:8765"
DEFAULT_GITHUB_REPO = "ersinkoc/phonebox"


def _find_adb() -> Path:
    found = shutil.which("adb")
    if found:
        return Path(found)
    winget_root = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "Microsoft" / "WinGet" / "Packages"
    for cand in winget_root.glob("Google.PlatformTools*\\platform-tools\\adb.exe"):
        if cand.is_file():
            return cand
    return Path("adb.exe")


def _find_java() -> Path:
    found = shutil.which("java")
    if found:
        return Path(found)
    adoptium = Path(r"C:\Program Files\Eclipse Adoptium")
    if adoptium.is_dir():
        for cand in sorted(adoptium.glob("jdk-*\\bin\\java.exe"), reverse=True):
            if cand.is_file():
                return cand
    return Path("java.exe")


ADB_EXE = _find_adb()
JAVA_EXE = _find_java()
SIGNER_JAR = REPO_ROOT / "tools" / "uber-apk-signer-1.3.0.jar"
BUILD_DIR = REPO_ROOT / "build"

DEFAULT_SERIAL = os.environ.get("PHONEBOX_ADB_SERIAL", "").strip()
PACKAGE_NAME = "net.oxog.phonebox.deskpanel"
MAX_LOG_BYTES = 1_000_000
KEEP_OLD_APKS = 3

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def setup_logging(verbose: bool = False) -> logging.Logger:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    # Trim oversized log cleanly
    try:
        if LOG_PATH.is_file() and LOG_PATH.stat().st_size > MAX_LOG_BYTES:
            tail = LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()[-400:]
            LOG_PATH.write_text("\n".join(tail) + "\n", encoding="utf-8")
    except OSError:
        pass

    logger = logging.getLogger("phonebox.auto_update")
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.handlers.clear()

    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    fh = logging.FileHandler(LOG_PATH, encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    if verbose:
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        logger.addHandler(sh)

    return logger


def run_hidden(cmd: list[str], timeout: int = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        creationflags=CREATE_NO_WINDOW,
    )


def http_json(path: str, method: str = "GET", timeout: float = 4.0) -> dict | None:
    req = urllib.request.Request(f"{AGENT_BASE_URL}{path}", method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return None


def is_adb_device_online(serial: str) -> bool:
    if not ADB_EXE.exists():
        return False
    try:
        proc = run_hidden([str(ADB_EXE), "devices"], timeout=10)
    except Exception:
        return False
    if proc.returncode != 0:
        return False
    for line in proc.stdout.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[0] == serial and parts[1] == "device":
            return True
    return False


def get_installed_version(serial: str) -> str | None:
    if not ADB_EXE.exists():
        return None
    try:
        proc = run_hidden(
            [str(ADB_EXE), "-s", serial, "shell", "dumpsys", "package", PACKAGE_NAME],
            timeout=15,
        )
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    m = re.search(r"versionName=([^\s]+)", proc.stdout)
    return m.group(1).strip() if m else None


def parse_version(v: str) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", v)]
    return tuple(nums) if nums else (0,)


def is_valid_complete_apk(apk_path: Path) -> bool:
    if not apk_path.is_file():
        return False
    try:
        size1 = apk_path.stat().st_size
        if size1 < 500_000:
            return False
        time.sleep(0.4)
        size2 = apk_path.stat().st_size
        if size1 != size2:
            return False
        with zipfile.ZipFile(apk_path, "r") as zf:
            names = set(zf.namelist())
            return "AndroidManifest.xml" in names and "assets/www/index.html" in names
    except (OSError, zipfile.BadZipFile):
        return False


def find_newest_local_apk_version() -> tuple[str, Path] | None:
    if not UPDATES_DIR.is_dir():
        return None
    best: tuple[tuple[int, ...], str, Path] | None = None
    for path in UPDATES_DIR.glob("PhoneBox-*.apk"):
        m = re.fullmatch(r"PhoneBox-(\d+(?:\.\d+)+)\.apk", path.name)
        if not m:
            continue
        ver = m.group(1)
        pv = parse_version(ver)
        if best is None or pv > best[0]:
            best = (pv, ver, path)
    if best and is_valid_complete_apk(best[2]):
        return (best[1], best[2])
    return None


def find_source_apk(version: str) -> Path | None:
    candidates = [
        UPDATES_DIR / f"PhoneBox-{version}.apk",
        PHONEBOX_LOCAL / f"PhoneBox-{version}.apk",
    ]
    for path in candidates:
        if is_valid_complete_apk(path):
            return path
    return None


def download_official_apk(version: str, repo: str, logger: logging.Logger) -> Path | None:
    """Fallback: fetch official PhoneBox-X.Y.Z.apk directly from GitHub Releases."""
    UPDATES_DIR.mkdir(parents=True, exist_ok=True)
    dest = UPDATES_DIR / f"PhoneBox-{version}.apk"
    tmp = UPDATES_DIR / f"PhoneBox-{version}.apk.part"
    url = f"https://github.com/{repo}/releases/download/v{version}/PhoneBox-{version}.apk"
    logger.info("Downloading official APK from %s", url)
    req = urllib.request.Request(url, headers={"User-Agent": "PhoneBoxCustomAutoUpdater/2.0"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp, tmp.open("wb") as out:
            shutil.copyfileobj(resp, out)
        if not is_valid_complete_apk(tmp):
            tmp.unlink(missing_ok=True)
            logger.warning("Downloaded APK failed validation: %s", url)
            return None
        tmp.replace(dest)
        logger.info("Downloaded official APK to %s", dest)
        return dest
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        logger.warning("Could not download official APK (%s): %s", url, exc)
        return None


def load_state() -> dict:
    if not STATE_PATH.is_file():
        return {}
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, indent=2), encoding="utf-8")


def acquire_lock() -> bool:
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    if LOCK_PATH.exists():
        try:
            age = time.time() - LOCK_PATH.stat().st_mtime
            if age < 300:
                return False
            LOCK_PATH.unlink(missing_ok=True)
        except OSError:
            return False
    try:
        fd = os.open(str(LOCK_PATH), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode("ascii"))
        os.close(fd)
        return True
    except OSError:
        return False


def release_lock() -> None:
    try:
        LOCK_PATH.unlink(missing_ok=True)
    except OSError:
        pass


def prune_old_apks(directory: Path, pattern: str, keep: int) -> None:
    try:
        files = sorted(
            (p for p in directory.glob(pattern) if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for old in files[keep:]:
            old.unlink(missing_ok=True)
    except OSError:
        pass


def build_sign_install(src_apk: Path, version: str, serial: str, logger: logging.Logger) -> Path:
    signed_dir = BUILD_DIR / "signed"
    signed_dir.mkdir(parents=True, exist_ok=True)
    for old in signed_dir.glob("*"):
        if old.is_file():
            old.unlink()

    unsigned_apk = BUILD_DIR / f"PhoneBox-{version}-patched.apk"
    logger.info("Patching %s -> %s", src_apk, unsigned_apk)
    patch_apk(src_apk, unsigned_apk)

    logger.info("Signing %s with uber-apk-signer (debug.keystore)", unsigned_apk)
    sign_proc = run_hidden(
        [str(JAVA_EXE), "-jar", str(SIGNER_JAR), "--apks", str(unsigned_apk), "--out", str(signed_dir)],
        timeout=120,
    )
    if sign_proc.returncode != 0:
        raise RuntimeError(
            f"uber-apk-signer failed (rc={sign_proc.returncode}): "
            f"{sign_proc.stdout.strip()} {sign_proc.stderr.strip()}"
        )

    signed_candidates = list(signed_dir.glob("*-aligned-debugSigned.apk"))
    if not signed_candidates:
        raise RuntimeError("No signed APK produced by uber-apk-signer")

    dest_apk = PHONEBOX_LOCAL / f"PhoneBox-{version}-custom.apk"
    shutil.copy2(signed_candidates[0], dest_apk)
    logger.info("Saved custom signed APK to %s", dest_apk)

    logger.info("Installing %s on %s via adb install -r", dest_apk, serial)
    inst_proc = run_hidden([str(ADB_EXE), "-s", serial, "install", "-r", str(dest_apk)], timeout=120)
    if inst_proc.returncode != 0 or "Success" not in inst_proc.stdout:
        raise RuntimeError(
            f"adb install failed (rc={inst_proc.returncode}): "
            f"{inst_proc.stdout.strip()} {inst_proc.stderr.strip()}"
        )

    run_hidden([str(ADB_EXE), "-s", serial, "shell", "am", "force-stop", PACKAGE_NAME], timeout=20)
    time.sleep(0.6)
    run_hidden(
        [
            str(ADB_EXE),
            "-s",
            serial,
            "shell",
            "monkey",
            "-p",
            PACKAGE_NAME,
            "-c",
            "android.intent.category.LAUNCHER",
            "1",
        ],
        timeout=20,
    )
    logger.info("Relaunched %s on %s", PACKAGE_NAME, serial)

    prune_old_apks(BUILD_DIR, "PhoneBox-*-patched.apk", KEEP_OLD_APKS)
    prune_old_apks(PHONEBOX_LOCAL, "PhoneBox-*-custom.apk", KEEP_OLD_APKS)
    return dest_apk


def resolve_target_version(info: dict | None, upd: dict | None) -> tuple[str, str]:
    """Return (target_version, github_repo) using agent API with local updates/ fallback."""
    repo = DEFAULT_GITHUB_REPO
    candidates: list[str] = []

    if upd and isinstance(upd.get("status"), dict):
        st = upd["status"]
        for key in ("latest", "agentVersion"):
            v = (st.get(key) or "").strip()
            if v:
                candidates.append(v)
        rel_url = (st.get("releaseUrl") or "").strip()
        m_repo = re.search(r"github\.com/([^/]+/[^/]+)/releases", rel_url)
        if m_repo:
            repo = m_repo.group(1)

    if info:
        v = (info.get("version") or "").strip()
        if v:
            candidates.append(v)

    local_best = find_newest_local_apk_version()
    if local_best:
        candidates.append(local_best[0])

    if not candidates:
        return ("", repo)

    best_ver = max(candidates, key=parse_version)
    return (best_ver, repo)


def resolve_adb_serial(explicit: str, info: dict | None) -> str:
    """Resolve Android ADB serial from CLI arg, PhoneBox config, agent /api/info, or adb devices."""
    if explicit:
        return explicit.strip()
    cfg_path = PHONEBOX_ROAMING / "config.json"
    if cfg_path.is_file():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            serial = str(cfg.get("deviceSerial") or "").strip()
            if serial and serial != "YOUR_ADB_DEVICE_SERIAL":
                return serial
            trusted = cfg.get("trustedUsbSerials") or []
            if trusted and isinstance(trusted[0], str) and trusted[0].strip():
                return trusted[0].strip()
        except Exception:
            pass
    devices = (info.get("devices") or []) if info else []
    if devices:
        return str(devices[0]).strip()
    if ADB_EXE.exists():
        try:
            proc = run_hidden([str(ADB_EXE), "devices"], timeout=10)
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    parts = line.strip().split()
                    if len(parts) >= 2 and parts[1] == "device":
                        return parts[0]
        except Exception:
            pass
    return ""


def run_once(serial: str, dry_run: bool, force: bool, logger: logging.Logger) -> int:
    info = http_json("/api/info")
    serial = resolve_adb_serial(serial, info)
    if not serial:
        logger.debug("No ADB device serial found; skipping.")
        return 0
    devices = (info.get("devices") or []) if info else []
    device_ready = (serial in devices) or is_adb_device_online(serial)
    if not device_ready:
        logger.debug("Device %s not connected; skipping.", serial)
        return 0

    upd = http_json("/api/update") if info else None
    latest, repo = resolve_target_version(info, upd)
    if not latest:
        logger.debug("No target version found; skipping.")
        return 0

    installed = get_installed_version(serial)
    if not installed:
        logger.debug("Could not query installed app version on %s; skipping.", serial)
        return 0

    needs_update = force or (parse_version(latest) > parse_version(installed))
    if not needs_update:
        # If agent still reports stale appVersion or previous signature error, nudge a refresh
        st = (upd or {}).get("status") or {}
        agent_app_ver = (st.get("appVersion") or "").strip()
        if info and (st.get("error") or (agent_app_ver and agent_app_ver != installed)):
            logger.info("Phone on %s but agent status stale (appVersion=%s, error=%s); refreshing /api/update/check.", installed, agent_app_ver, st.get("error"))
            http_json("/api/update/check", method="POST", timeout=10.0)
        else:
            logger.debug("Phone already up to date (installed=%s, latest=%s).", installed, latest)
        return 0

    src_apk = find_source_apk(latest)
    if not src_apk:
        src_apk = download_official_apk(latest, repo, logger)
    if not src_apk:
        logger.info(
            "Update %s needed (installed=%s), waiting for official APK in %s.",
            latest,
            installed,
            UPDATES_DIR,
        )
        return 0

    patch_hash = patch_sources_hash()
    state = load_state()
    if (
        not force
        and state.get("failedVersion") == latest
        and state.get("failedPatchHash") == patch_hash
    ):
        logger.debug(
            "Skipping version %s because patching failed deterministically for current patch sources.",
            latest,
        )
        return 0

    if dry_run:
        logger.info(
            "[DRY-RUN] Would patch, sign, and install %s (installed=%s -> latest=%s) on %s.",
            src_apk,
            installed,
            latest,
            serial,
        )
        return 0

    logger.info("Detected PhoneBox update: phone=%s -> latest=%s (src=%s)", installed, latest, src_apk)
    try:
        dest_apk = build_sign_install(src_apk, latest, serial, logger)
        verified = get_installed_version(serial)
        if verified != latest:
            raise RuntimeError(f"Post-install version mismatch: expected {latest}, got {verified}")

        # Let the app reconnect and nudge PhoneBoxAgent to clear the update banner
        if info:
            time.sleep(3.0)
            http_json("/api/update/check", method="POST", timeout=10.0)

        state["lastSuccessVersion"] = latest
        state["lastSuccessAt"] = datetime.now().isoformat(timespec="seconds")
        state["lastCustomApk"] = str(dest_apk)
        state["lastPatchHash"] = patch_hash
        for k in ("failedVersion", "failedPatchHash", "failedError", "failedAt", "lastTransientError"):
            state.pop(k, None)
        save_state(state)
        logger.info("Successfully auto-updated %s to custom PhoneBox %s.", serial, latest)
        return 0
    except (AssertionError, SyntaxError) as exc:
        # Deterministic patch error: pause retries for this exact version until patch sources change
        logger.exception("Deterministic patch error for %s: %s", latest, exc)
        state["failedVersion"] = latest
        state["failedPatchHash"] = patch_hash
        state["failedError"] = str(exc)
        state["failedAt"] = datetime.now().isoformat(timespec="seconds")
        save_state(state)
        return 1
    except Exception as exc:
        # Transient error (ADB/USB/network/signing): log and retry automatically on next tick
        logger.exception("Transient auto-update error for %s (will retry automatically): %s", latest, exc)
        state["lastTransientError"] = f"{datetime.now().isoformat(timespec='seconds')}: {exc}"
        save_state(state)
        return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Auto-patch and install PhoneBox custom APK updates.")
    parser.add_argument("--serial", default=DEFAULT_SERIAL, help="Android ADB serial")
    parser.add_argument("--dry-run", action="store_true", help="Check only; do not build or install")
    parser.add_argument("--force", action="store_true", help="Rebuild/reinstall even if versions match")
    parser.add_argument("--verbose", action="store_true", help="Also log debug info to stdout")
    args = parser.parse_args()

    logger = setup_logging(verbose=args.verbose)
    if not acquire_lock():
        logger.debug("Another auto_update_apk.py instance is running; exiting.")
        return 0
    try:
        return run_once(args.serial, args.dry_run, args.force, logger)
    finally:
        release_lock()


if __name__ == "__main__":
    raise SystemExit(main())
