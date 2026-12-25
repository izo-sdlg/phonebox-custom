"""Apply all custom PhoneBox Android APK customizations cleanly without fragile upstream JS regexes.

Architecture:
- Injects ONLY `<link rel="stylesheet" href="pb_custom.css">` and swaps the module entry
  `<script type="module" src="main.js">` -> `<script type="module" src="pb_custom.js">`
  inside `assets/www/index.html`.
- Bundles self-contained `assets/www/pb_custom.css`, `assets/www/pb_custom.js`, and
  `assets/www/lyrics_overlay.js`.
- `pb_custom.js` installs property interceptors on `registry.js`'s `W` object BEFORE
  dynamically importing `./main.js`, so zero upstream CSS/JS files need to be patched.
"""
from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
ASSETS_DIR = Path(__file__).resolve().parent / "assets"

CUSTOM_CSS_PRELUDE = (
    "/* PhoneBox custom: hide musical note placeholder once album art loads */\n"
    ".art-wrap img.on { z-index: 2; }\n"
    ".art-ph { z-index: 1; transition: opacity .35s; }\n"
    ".art-wrap img.on + .art-ph { opacity: 0; pointer-events: none; }\n"
    ".pb-poster-art .art-wrap img { object-position: center 28%; }\n\n"
)


def _find_node() -> str | None:
    node = shutil.which("node")
    if node:
        return node
    default_win = Path(r"C:\Program Files\nodejs\node.exe")
    return str(default_win) if default_win.is_file() else None


def _check_js_syntax(js: str, label: str) -> None:
    """Validate bundled ES module syntax via Node before writing the APK."""
    node = _find_node()
    if not node:
        return
    proc = subprocess.run(
        [node, "--input-type=module", "--check"],
        input=js,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
        creationflags=CREATE_NO_WINDOW,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise SyntaxError(f"Bundled JS syntax check failed for {label}:\n{err}")


def patch_sources_hash() -> str:
    """Return a combined SHA-256 hash of patch_apk.py and all bundled custom assets."""
    h = hashlib.sha256()
    files = [
        Path(__file__).resolve(),
        ASSETS_DIR / "pb_custom.js",
        ASSETS_DIR / "lyrics_overlay.js",
        ASSETS_DIR / "lyrics_overlay.css",
    ]
    for path in files:
        h.update(path.name.encode("utf-8"))
        if path.is_file():
            h.update(path.read_bytes())
    return h.hexdigest()


def patch_index_html(html: str) -> str:
    # 1. Inject custom stylesheet before </head>
    if 'href="pb_custom.css"' not in html and "href='pb_custom.css'" not in html:
        new_html, count = re.subn(
            r"</head>",
            '<link rel="stylesheet" href="pb_custom.css">\n</head>',
            html,
            count=1,
            flags=re.IGNORECASE,
        )
        if count != 1:
            raise AssertionError("Could not find </head> in assets/www/index.html")
        html = new_html

    # 2. Boot through pb_custom.js instead of main.js directly so widget interceptors
    #    attach before widgets/*.js execute and before main.js calls buildLayout()
    if 'src="pb_custom.js"' not in html and "src='pb_custom.js'" not in html:
        new_html, count = re.subn(
            r'<script\b([^>]*\btype\s*=\s*["\']module["\'][^>]*)\bsrc\s*=\s*["\'](?:\./)?main\.js(?:\?[^"\']*)?["\']([^>]*)>\s*</script>',
            r'<script\1src="pb_custom.js"\2></script>',
            html,
            count=1,
            flags=re.IGNORECASE,
        )
        if count != 1:
            # Fallback: src before type attribute
            new_html, count = re.subn(
                r'<script\b([^>]*)\bsrc\s*=\s*["\'](?:\./)?main\.js(?:\?[^"\']*)?["\']([^>]*\btype\s*=\s*["\']module["\'][^>]*)>\s*</script>',
                r'<script\1src="pb_custom.js"\2></script>',
                html,
                count=1,
                flags=re.IGNORECASE,
            )
        if count != 1:
            raise AssertionError("Could not find module script tag for main.js in assets/www/index.html")
        html = new_html

    return html


def patch_apk(src_apk: Path, unsigned_apk: Path) -> None:
    unsigned_apk.parent.mkdir(parents=True, exist_ok=True)

    pb_custom_js_text = (ASSETS_DIR / "pb_custom.js").read_text(encoding="utf-8")
    _check_js_syntax(pb_custom_js_text, "assets/www/pb_custom.js")

    overlay_js_text = (ASSETS_DIR / "lyrics_overlay.js").read_text(encoding="utf-8")
    _check_js_syntax(overlay_js_text, "assets/www/lyrics_overlay.js")

    overlay_css_text = (ASSETS_DIR / "lyrics_overlay.css").read_text(encoding="utf-8")
    pb_custom_css_bytes = (CUSTOM_CSS_PRELUDE + overlay_css_text).encode("utf-8")

    bundled = {
        "assets/www/pb_custom.css": pb_custom_css_bytes,
        "assets/www/pb_custom.js": pb_custom_js_text.encode("utf-8"),
        "assets/www/lyrics_overlay.js": overlay_js_text.encode("utf-8"),
    }

    patched_index = False
    with zipfile.ZipFile(src_apk, "r") as zin, zipfile.ZipFile(unsigned_apk, "w") as zout:
        for item in zin.infolist():
            # Strip existing signature files so uber-apk-signer re-signs cleanly
            if item.filename.startswith("META-INF/") and item.filename.endswith(
                (".SF", ".RSA", ".DSA", ".EC", ".MF")
            ):
                continue

            # Replace any previously bundled copies cleanly
            if item.filename in bundled:
                continue

            data = zin.read(item.filename)

            if item.filename == "assets/www/index.html":
                data = patch_index_html(data.decode("utf-8")).encode("utf-8")
                patched_index = True
                print("Patched assets/www/index.html (pb_custom.css + pb_custom.js boot loader)")

            # Preserve original compression type (critical for resources.arsc / .so on Android 11+)
            zi = zipfile.ZipInfo(item.filename)
            zi.compress_type = item.compress_type
            zi.date_time = item.date_time
            zi.external_attr = item.external_attr
            zout.writestr(zi, data)

        if not patched_index:
            raise AssertionError("assets/www/index.html not found in APK")

        for rel_path, payload in bundled.items():
            zi_add = zipfile.ZipInfo(rel_path)
            zi_add.compress_type = zipfile.ZIP_DEFLATED
            zout.writestr(zi_add, payload)
            print(f"Added {rel_path}")

    print("Unsigned patched APK written:", unsigned_apk)


def main() -> None:
    parser = argparse.ArgumentParser(description="Patch official PhoneBox APK with all custom fixes.")
    parser.add_argument("--src", required=True, type=Path, help="Path to official PhoneBox-X.Y.Z.apk")
    parser.add_argument("--out", required=True, type=Path, help="Output path for unsigned patched APK")
    args = parser.parse_args()
    patch_apk(args.src, args.out)


if __name__ == "__main__":
    main()
