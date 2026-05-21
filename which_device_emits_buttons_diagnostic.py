#!/usr/bin/env python3
"""
which_device_emits_buttons_diagnostic.py

Opens EVERY readable input device (without grabbing) and prints, for each mouse-button or
side/back press/release, which device node + name produced it. Use to discover which node actually
delivers your physical clicks (e.g. the raw mouse vs. a keyd/virtual pointer).

Run:  sudo python3 which_device_emits_buttons_diagnostic.py
Then click LEFT, RIGHT, MIDDLE, and the BACK side button once each. Ctrl-C to stop.
"""

import asyncio

import evdev
from evdev import InputDevice, ecodes


WATCHED_BUTTON_CODES = {
    ecodes.BTN_LEFT: "LEFT",
    ecodes.BTN_RIGHT: "RIGHT",
    ecodes.BTN_MIDDLE: "MIDDLE",
    ecodes.BTN_SIDE: "SIDE(back)",
    ecodes.BTN_BACK: "BACK",
    ecodes.BTN_EXTRA: "EXTRA(fwd)",
}


async def watch_device(device):
    async for event in device.async_read_loop():
        if event.type == ecodes.EV_KEY and event.code in WATCHED_BUTTON_CODES:
            action = "down" if event.value == 1 else ("up" if event.value == 0 else str(event.value))
            print(
                f"{device.path:18s} {WATCHED_BUTTON_CODES[event.code]:11s} {action:5s}"
                f"  <- {device.name}",
                flush=True,
            )


async def main():
    devices = []
    for device_path in evdev.list_devices():
        try:
            device = InputDevice(device_path)
        except (PermissionError, OSError):
            continue
        key_caps = set(device.capabilities(verbose=False).get(ecodes.EV_KEY, []))
        if key_caps & set(WATCHED_BUTTON_CODES):
            devices.append(device)

    if not devices:
        print("No readable device exposes mouse buttons (need root?).")
        return

    print("Watching these devices for button events (click now):")
    for device in devices:
        print(f"  {device.path}  {device.name}")
    print("-" * 60, flush=True)

    await asyncio.gather(*(watch_device(device) for device in devices))


if __name__ == "__main__":
    try:
        asyncio.get_event_loop().run_until_complete(main())
    except KeyboardInterrupt:
        pass
