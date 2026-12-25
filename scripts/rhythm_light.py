"""Rhythm Light Control (com.ftd.drgb3) BLE Advertisement Controller for Windows / PhoneBox.

Supports the full com.ftd.drgb3 protocol:
  - Power ON / OFF (CmdLightSwitch: 0x45 0x09)
  - RGB Color (CmdColorChange: 0x45 0x11 flag=0x02)
  - Brightness 0..100 (CmdBrightnessChange: 0x45 0x11 flag=0x04)
  - Classic RGB modes 0..28 (CmdMode: 0x45 0x4F, wire mode = 0x40 + idx)
  - Symphony / Fantasy RGB modes type 1..8, mode 1..47 (CmdModeFantasy: 0x45 0x4B)
"""
import json
import os
import random
import sys
import time
from pathlib import Path

from winrt.windows.devices.bluetooth.advertisement import (
    BluetoothLEAdvertisementPublisher,
    BluetoothLEAdvertisementPublisherStatus,
    BluetoothLEManufacturerData,
)
from winrt.windows.storage.streams import DataWriter

NETWORK_ID = bytes([0x49, 0x4C, 0x4D])  # "ILM"
MANUFACTURER_ID = (NETWORK_ID[1] << 8) | NETWORK_ID[0]  # 0x4C49
GROUP_ID = bytes([0xFF, 0xFF])
LTTL = 0xFF
CTL = 0x03

STATE_PATH = Path(os.environ.get("APPDATA", ".")) / "PhoneBox" / "rhythm_light_state.json"


def calculate_sec_key(rand_int: int) -> int:
    hi = (rand_int >> 8) & 0xFF
    lo = rand_int & 0xFF
    mid = ((hi << 4) | (lo >> 4)) & 0xFF
    return ((hi + mid + lo) ^ 0x86) & 0xFF


def build_manufacturer_payload(cmd_data: bytes) -> bytes:
    rand_int = random.randint(0, 0xFFFF)
    hi = (rand_int >> 8) & 0xFF
    lo = rand_int & 0xFF
    sec_key = calculate_sec_key(rand_int)
    return (
        bytes([NETWORK_ID[2], hi, lo])
        + GROUP_ID
        + bytes([LTTL, sec_key, CTL, len(cmd_data) & 0xFF])
        + cmd_data
    )


def speed_to_wire(speed_pct: int) -> int:
    """App formula: int(((100 - speed) / 100.0) * 30.0). 100% = fastest (0), 0% = slowest (30)."""
    speed_pct = max(0, min(100, int(speed_pct)))
    return int(((100 - speed_pct) / 100.0) * 30.0)


def cmd_light_switch(on: bool) -> bytes:
    return bytes([0xFF, 0x45, 0x09, 0x01 if on else 0x00])


def cmd_color(r: int, g: int, b: int) -> bytes:
    return bytes([0xFF, 0x45, 0x11, 0x02, 0x00, r & 0xFF, g & 0xFF, b & 0xFF, 0x00, 0x02, 0x00])


def cmd_brightness(level: int) -> bytes:
    level = max(0, min(100, int(level)))
    return bytes([0xFF, 0x45, 0x11, 0x04, 0x00, 0x00, 0x00, 0x00, level & 0xFF, 0x02, 0x00])


def cmd_classic_mode(index_0_to_28: int, brightness: int = 100, speed: int = 60) -> bytes:
    # CmdMode: [0xFF, 0x45, 0x4F, (0x40 + index), 0x01, 0x00, 0xFF, brightness, wire_speed]
    wire_mode = (0x40 + max(0, min(28, int(index_0_to_28)))) & 0xFF
    brightness = max(0, min(100, int(brightness)))
    wire_speed = speed_to_wire(speed)
    return bytes([0xFF, 0x45, 0x4F, wire_mode, 0x01, 0x00, 0xFF, brightness, wire_speed])


def cmd_fantasy_mode(mode_type: int, mode_num: int, brightness: int = 100, speed: int = 60) -> bytes:
    # CmdModeFantasy: [0xFF, 0x45, 0x4B, modeType(1..8), mode(1..47), 0x2C, 0x01, 0xFF, brightness, wire_speed]
    mode_type = max(1, min(8, int(mode_type)))
    mode_num = max(1, min(47, int(mode_num)))
    brightness = max(0, min(100, int(brightness)))
    wire_speed = speed_to_wire(speed)
    return bytes([0xFF, 0x45, 0x4B, mode_type, mode_num, 0x2C, 0x01, 0xFF, brightness, wire_speed])


def broadcast(cmd_data: bytes, duration_sec: float = 0.45, verbose: bool = False) -> bool:
    payload = build_manufacturer_payload(cmd_data)
    if verbose:
        print(f"Broadcasting mfg_id=0x{MANUFACTURER_ID:04X} payload={payload.hex()}")

    writer = DataWriter()
    writer.write_bytes(payload)

    mfg = BluetoothLEManufacturerData()
    mfg.company_id = MANUFACTURER_ID
    mfg.data = writer.detach_buffer()

    publisher = BluetoothLEAdvertisementPublisher()
    publisher.advertisement.manufacturer_data.append(mfg)
    publisher.start()

    deadline = time.monotonic() + 2.0
    while (
        publisher.status
        in (
            BluetoothLEAdvertisementPublisherStatus.CREATED,
            BluetoothLEAdvertisementPublisherStatus.WAITING,
        )
        and time.monotonic() < deadline
    ):
        time.sleep(0.02)

    status = publisher.status
    if verbose:
        print(f"Publisher status: {status}")

    time.sleep(duration_sec)
    publisher.stop()
    return status == BluetoothLEAdvertisementPublisherStatus.STARTED


def load_state() -> dict:
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {"on": True}


def save_state(state: dict) -> None:
    try:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(json.dumps(state), encoding="utf-8")
    except Exception:
        pass


def parse_hex_color(value: str) -> tuple[int, int, int]:
    s = value.lstrip("#")
    if len(s) != 6:
        raise ValueError(f"Invalid hex color: {value}")
    return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)


def main() -> int:
    args = [a for a in sys.argv[1:] if a != "--verbose"]
    verbose = "--verbose" in sys.argv[1:]
    if not args:
        print("Usage: rhythm_light.py <on|off|toggle|power 0|1|rgb INT|color #RRGGBB|brightness 0-100|classic 0-28 [bright] [speed]|fantasy 1-8 1-47 [bright] [speed]|effect PACKED>")
        return 1

    action = args[0].lower()
    state = load_state()

    if action == "on":
        ok = broadcast(cmd_light_switch(True), verbose=verbose)
        state["on"] = True
    elif action == "off":
        ok = broadcast(cmd_light_switch(False), verbose=verbose)
        state["on"] = False
    elif action == "power":
        on = int(float(args[1])) != 0 if len(args) >= 2 else True
        ok = broadcast(cmd_light_switch(on), verbose=verbose)
        state["on"] = on
    elif action == "toggle":
        new_on = not state.get("on", True)
        ok = broadcast(cmd_light_switch(new_on), verbose=verbose)
        state["on"] = new_on
    elif action == "rgb":
        val = int(float(args[1])) & 0xFFFFFF
        r, g, b = (val >> 16) & 0xFF, (val >> 8) & 0xFF, val & 0xFF
        ok = broadcast(cmd_color(r, g, b), verbose=verbose)
        state.update({"on": True, "color": [r, g, b]})
    elif action == "color":
        if len(args) == 2:
            r, g, b = parse_hex_color(args[1])
        else:
            r, g, b = int(args[1]), int(args[2]), int(args[3])
        ok = broadcast(cmd_color(r, g, b), verbose=verbose)
        state.update({"on": True, "color": [r, g, b]})
    elif action == "brightness":
        level = int(float(args[1]))
        ok = broadcast(cmd_brightness(level), verbose=verbose)
        state["brightness"] = max(0, min(100, level))
    elif action == "classic":
        idx = int(float(args[1]))
        bright = int(float(args[2])) if len(args) >= 3 else 100
        speed = int(float(args[3])) if len(args) >= 4 else 60
        ok = broadcast(cmd_classic_mode(idx, bright, speed), verbose=verbose)
        state.update({"on": True, "modeType": 0, "mode": idx, "brightness": bright, "speed": speed})
    elif action == "fantasy":
        mtype = int(float(args[1]))
        mnum = int(float(args[2]))
        bright = int(float(args[3])) if len(args) >= 4 else 100
        speed = int(float(args[4])) if len(args) >= 5 else 60
        ok = broadcast(cmd_fantasy_mode(mtype, mnum, bright, speed), verbose=verbose)
        state.update({"on": True, "modeType": mtype, "mode": mnum, "brightness": bright, "speed": speed})
    elif action == "effect":
        # Packed integer: modeType*100_000_000 + modeNum*1_000_000 + brightness*1_000 + speed
        packed = int(float(args[1]))
        mtype = packed // 100_000_000
        mnum = (packed // 1_000_000) % 100
        bright = (packed // 1_000) % 1_000
        speed = packed % 1_000
        if mtype == 0:
            ok = broadcast(cmd_classic_mode(mnum, bright, speed), verbose=verbose)
        else:
            ok = broadcast(cmd_fantasy_mode(mtype, mnum, bright, speed), verbose=verbose)
        state.update({"on": True, "modeType": mtype, "mode": mnum, "brightness": bright, "speed": speed})
    else:
        print(f"Unknown action: {action}")
        return 1

    save_state(state)
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
