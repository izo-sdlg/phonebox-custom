"""Apply exact-byte-length CSS patch to PhoneBoxAgent.exe (hides musical note on PC preview)."""
import argparse
import os
import shutil
import sys
from pathlib import Path

OLD_CSS = (
    b".art-wrap img.on { opacity: 1; }\n"
    b".art-ph { position: absolute; top: 0; right: 0; bottom: 0; left: 0; "
    b"display: grid; place-items: center; font-size: 34px; color: rgba(255, 255, 255, .5); }"
)
NEW_CSS = (
    b".art-wrap img.on{opacity:1;z-index:2}\n"
    b".art-ph{position:absolute;inset:0;display:grid;place-items:center;"
    b"font-size:34px;color:#ffffff80;z-index:1}.art-wrap img.on+.art-ph{opacity:0}"
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Patch embedded style.css inside PhoneBoxAgent.exe (stop PhoneBoxAgent first!)."
    )
    parser.add_argument(
        "--exe",
        type=Path,
        default=Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "PhoneBox" / "app" / "PhoneBoxAgent.exe",
        help="Path to PhoneBoxAgent.exe",
    )
    parser.add_argument("--backup", type=Path, default=None, help="Optional backup path for original exe")
    args = parser.parse_args()

    exe = args.exe
    if not exe.exists():
        print(f"ERROR: Not found: {exe}")
        return 1

    data = exe.read_bytes()
    if NEW_CSS in data:
        print("Already patched!")
        return 0

    count = data.count(OLD_CSS)
    if count != 1:
        print(f"ERROR: Expected 1 match for embedded CSS, found {count}.")
        return 2

    assert len(NEW_CSS) <= len(OLD_CSS)
    padded = NEW_CSS + b" " * (len(OLD_CSS) - len(NEW_CSS))

    if args.backup:
        shutil.copy2(exe, args.backup)
        print(f"Backed up original exe to: {args.backup}")

    patched = data.replace(OLD_CSS, padded, 1)
    assert len(patched) == len(data)
    exe.write_bytes(patched)
    print(f"Patched {exe} successfully (size unchanged: {len(patched)} bytes).")
    print("Remember: launch PhoneBoxAgent.exe from Start Menu or Win + R (NOT from an isolated terminal).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
