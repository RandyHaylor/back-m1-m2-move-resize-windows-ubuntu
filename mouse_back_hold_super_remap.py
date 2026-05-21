#!/usr/bin/env python3
"""
mouse_back_hold_super_remap.py

Ubuntu 22.04 / X11 / GNOME mouse-button remapper for one-handed window move/resize.

Behavior:

  * The mouse "back" button fires NOTHING on press. The combo arms INSTANTLY: from the moment back
    is held, a left/right press engages the window action with zero delay.
  * On back RELEASE, if no combo engaged during the hold:
      - hold was < BACK_TAP_MAX_HOLD_SECONDS -> emit a normal back TAP (press+release).
      - hold was >= BACK_TAP_MAX_HOLD_SECONDS -> emit NOTHING (back suppressed).

  * Super (Win / KEY_LEFTMETA) is CLICK-GATED: emitted only when the first left/right button is
    pressed while back is held (never on its own). Super-up is emitted when back is released. So
    Super is never sent without an immediately-following click.

  * While Super is active (armed + a click engaged it):
      - The RIGHT button emits MIDDLE (BTN_MIDDLE) instead of right  -> right-drag = resize.
      - Left / middle / movement / wheel pass through unchanged       -> left-drag  = move.
      - If back is released while the remapped middle is still held, middle-up is emitted (cleanup),
        and the eventual physical right-release is consumed so no spurious right click escapes.

Net effect with GNOME's default mouse-button-modifier = <Super>:
    back-hold + left-drag  -> move window
    back-hold + right-drag -> resize window

It grabs the physical mouse device(s) and re-emits all events through a single uinput virtual
device (so the back press can be suppressed and right can be turned into middle).

Usage:
    python3 mouse_back_hold_super_remap.py            # run the remapper
    python3 mouse_back_hold_super_remap.py --list      # list input devices + button caps, then exit
    python3 mouse_back_hold_super_remap.py --debug     # run with verbose event logging to stderr

Environment overrides:
    MOUSE_REMAP_DEVICE_MATCH   substring matched (case-insensitive) against each device .name to
                               select which physical device(s) to grab. Default: "impact"
    MOUSE_REMAP_HOLD_SECONDS   hold threshold in seconds. Default: 0.2
"""

import asyncio
import os
import signal
import sys
import time

import evdev
from evdev import InputDevice, UInput, ecodes


# --- Configuration -----------------------------------------------------------------------------

# The combo (back + left/right) arms INSTANTLY while back is held — there is no arming delay.
# This value is only the release-time cutoff: if back is released with no combo having engaged,
# a real back TAP is emitted only when the hold was shorter than this; a longer hold is suppressed.
BACK_TAP_MAX_HOLD_SECONDS = float(os.environ.get("MOUSE_REMAP_BACK_TAP_MAX_SECONDS", "0.5"))
DEVICE_NAME_MATCH_SUBSTRING = os.environ.get("MOUSE_REMAP_DEVICE_MATCH", "impact").lower()

# A mouse "back" button is reported as BTN_SIDE on most mice, but some report BTN_BACK.
BACK_BUTTON_CODES = (ecodes.BTN_SIDE, ecodes.BTN_BACK)

# Event types we mirror onto the virtual device.
FORWARDED_EVENT_TYPES = (ecodes.EV_KEY, ecodes.EV_REL, ecodes.EV_MSC)

VIRTUAL_DEVICE_NAME = "mouse-back-hold-super-remap (virtual)"

# Human-readable names for the EV_KEY codes we care about, used only in --debug logging.
KEY_CODE_DEBUG_NAMES = {
    ecodes.BTN_LEFT: "BTN_LEFT",
    ecodes.BTN_RIGHT: "BTN_RIGHT",
    ecodes.BTN_MIDDLE: "BTN_MIDDLE",
    ecodes.BTN_SIDE: "BTN_SIDE",
    ecodes.BTN_BACK: "BTN_BACK",
    ecodes.BTN_EXTRA: "BTN_EXTRA",
    ecodes.KEY_LEFTMETA: "KEY_LEFTMETA",
}


def log_debug(debug_enabled, message):
    if debug_enabled:
        print(message, file=sys.stderr, flush=True)


# --- Device discovery --------------------------------------------------------------------------

# Any of these present in a device's EV_KEY caps marks it as a pointer interface worth grabbing.
POINTER_BUTTON_CODES = (
    ecodes.BTN_LEFT,
    ecodes.BTN_RIGHT,
    ecodes.BTN_MIDDLE,
    ecodes.BTN_SIDE,
    ecodes.BTN_BACK,
    ecodes.BTN_EXTRA,
)


def device_key_capabilities(device):
    """Set of EV_KEY codes the device can emit (empty set if none)."""
    capabilities = device.capabilities(verbose=False)
    return set(capabilities.get(ecodes.EV_KEY, []))


def find_matching_source_devices(name_match_substring):
    """Return InputDevices whose .name matches AND that expose at least one mouse button.

    The button requirement excludes a mouse's sibling keyboard / consumer-control / system-control
    HID interfaces (which share the same product name), so we only grab actual pointer node(s).
    """
    matched = []
    for device_path in evdev.list_devices():
        try:
            device = InputDevice(device_path)
        except (PermissionError, OSError):
            continue
        name_matches = name_match_substring in device.name.lower()
        has_pointer_button = bool(device_key_capabilities(device) & set(POINTER_BUTTON_CODES))
        if name_matches and has_pointer_button:
            matched.append(device)
        else:
            device.close()
    return matched


def build_virtual_device_capabilities(source_devices):
    """Merge the forwarded capabilities of every source device, plus the codes we synthesize."""
    merged = {}
    for device in source_devices:
        capabilities = device.capabilities(verbose=False)
        for event_type, codes in capabilities.items():
            if event_type not in FORWARDED_EVENT_TYPES:
                continue
            bucket = merged.setdefault(event_type, set())
            for code in codes:
                # EV_KEY / EV_REL / EV_MSC codes are plain ints (no AbsInfo tuples here).
                bucket.add(code)

    key_bucket = merged.setdefault(ecodes.EV_KEY, set())
    for required_code in (
        ecodes.KEY_LEFTMETA,
        ecodes.BTN_LEFT,
        ecodes.BTN_RIGHT,
        ecodes.BTN_MIDDLE,
        ecodes.BTN_SIDE,
        ecodes.BTN_BACK,
    ):
        key_bucket.add(required_code)

    return {event_type: sorted(codes) for event_type, codes in merged.items()}


# --- The remapper state machine ----------------------------------------------------------------

class MouseBackHoldSuperRemapper:
    def __init__(self, source_devices, virtual_device, debug_enabled=False):
        self.source_devices = source_devices
        self.virtual_device = virtual_device
        self.debug_enabled = debug_enabled

        self.back_button_is_physically_down = False
        self.back_button_press_monotonic_time = 0.0
        self.super_modifier_is_active = False
        self.right_button_remapped_to_middle_is_active = False
        self.right_button_is_physically_down = False
        self.suppress_next_right_release = False

    # -- low-level emit helpers --

    def _emit(self, event_type, code, value):
        self.virtual_device.write(event_type, code, value)

    def _syn(self):
        self.virtual_device.syn()

    def _emit_synthetic_click(self, code):
        """Emit a full press+release of a key/button as one synced action."""
        self._emit(ecodes.EV_KEY, code, 1)
        self._syn()
        self._emit(ecodes.EV_KEY, code, 0)
        self._syn()

    def _press_super_if_needed(self):
        if not self.super_modifier_is_active:
            log_debug(self.debug_enabled, "  -> Super DOWN")
            self._emit(ecodes.EV_KEY, ecodes.KEY_LEFTMETA, 1)
            self._syn()
            self.super_modifier_is_active = True

    # -- per-event dispatch --

    def process_event(self, event):
        if self.debug_enabled and event.type == ecodes.EV_KEY:
            code_name = KEY_CODE_DEBUG_NAMES.get(event.code, str(event.code))
            log_debug(
                self.debug_enabled,
                f"[EV_KEY] code={code_name} value={event.value} "
                f"back_down={self.back_button_is_physically_down} "
                f"super={self.super_modifier_is_active}",
            )
        if event.type == ecodes.EV_KEY and event.code in BACK_BUTTON_CODES:
            self._handle_back_button(event)
            return
        if event.type == ecodes.EV_KEY and event.code == ecodes.BTN_RIGHT:
            self._handle_right_button(event)
            return
        if event.type == ecodes.EV_KEY and event.code == ecodes.BTN_LEFT:
            self._handle_left_button(event)
            return
        # Everything else (movement, wheel, middle, MSC_SCAN, SYN) passes through unchanged.
        if event.type in FORWARDED_EVENT_TYPES or event.type == ecodes.EV_SYN:
            self._emit(event.type, event.code, event.value)

    def _handle_back_button(self, event):
        if event.value == 1:  # press
            log_debug(self.debug_enabled, "back DOWN")
            self.back_button_is_physically_down = True
            self.back_button_press_monotonic_time = time.monotonic()
            return
        if event.value == 0:  # release
            log_debug(self.debug_enabled, "back UP")
            self.back_button_is_physically_down = False
            hold_duration_seconds = time.monotonic() - self.back_button_press_monotonic_time

            if self.super_modifier_is_active:
                # A move/resize combo engaged during this hold -> do NOT emit a back tap.
                if self.right_button_remapped_to_middle_is_active:
                    log_debug(self.debug_enabled, "  -> middle UP (cleanup, right still held)")
                    self._emit(ecodes.EV_KEY, ecodes.BTN_MIDDLE, 0)
                    self._syn()
                    self.right_button_remapped_to_middle_is_active = False
                    if self.right_button_is_physically_down:
                        self.suppress_next_right_release = True
                log_debug(self.debug_enabled, "  -> Super UP")
                self._emit(ecodes.EV_KEY, ecodes.KEY_LEFTMETA, 0)
                self._syn()
                self.super_modifier_is_active = False
            elif hold_duration_seconds < BACK_TAP_MAX_HOLD_SECONDS:
                # Short hold with no combo -> deliver a real back click.
                log_debug(self.debug_enabled, "  -> back TAP")
                self._emit_synthetic_click(ecodes.BTN_SIDE)
            else:
                # Held >= cutoff with no combo -> suppress entirely (no back, no Super).
                log_debug(self.debug_enabled, "  -> long hold, no combo: suppressed")

    def _handle_left_button(self, event):
        if event.value == 1:  # press
            if self.back_button_is_physically_down:
                log_debug(self.debug_enabled, "left DOWN (back held)")
                self._press_super_if_needed()
            self._emit(ecodes.EV_KEY, ecodes.BTN_LEFT, 1)
        elif event.value == 0:  # release
            self._emit(ecodes.EV_KEY, ecodes.BTN_LEFT, 0)
        else:  # autorepeat (value 2) — forward as-is
            self._emit(ecodes.EV_KEY, ecodes.BTN_LEFT, event.value)

    def _handle_right_button(self, event):
        if event.value == 1:  # press
            self.right_button_is_physically_down = True
            if self.back_button_is_physically_down or self.super_modifier_is_active:
                log_debug(self.debug_enabled, "right DOWN -> middle (back held/super)")
                self._press_super_if_needed()
                self._emit(ecodes.EV_KEY, ecodes.BTN_MIDDLE, 1)
                self.right_button_remapped_to_middle_is_active = True
            else:
                self._emit(ecodes.EV_KEY, ecodes.BTN_RIGHT, 1)
        elif event.value == 0:  # release
            self.right_button_is_physically_down = False
            if self.right_button_remapped_to_middle_is_active:
                log_debug(self.debug_enabled, "right UP -> middle UP")
                self._emit(ecodes.EV_KEY, ecodes.BTN_MIDDLE, 0)
                self.right_button_remapped_to_middle_is_active = False
            elif self.suppress_next_right_release:
                log_debug(self.debug_enabled, "right UP -> suppressed (cleanup already done)")
                self.suppress_next_right_release = False
            else:
                self._emit(ecodes.EV_KEY, ecodes.BTN_RIGHT, 0)
        else:  # autorepeat — forward as-is
            self._emit(ecodes.EV_KEY, ecodes.BTN_RIGHT, event.value)

    # -- shutdown safety --

    def release_all_synthetic_state(self):
        """Release anything we may be holding so nothing gets stuck on exit."""
        if self.right_button_remapped_to_middle_is_active:
            self._emit(ecodes.EV_KEY, ecodes.BTN_MIDDLE, 0)
            self.right_button_remapped_to_middle_is_active = False
        if self.super_modifier_is_active:
            self._emit(ecodes.EV_KEY, ecodes.KEY_LEFTMETA, 0)
            self.super_modifier_is_active = False
        self._syn()


# --- Run loop ----------------------------------------------------------------------------------

async def pump_device_events(device, remapper):
    async for event in device.async_read_loop():
        remapper.process_event(event)


async def run_remapper(debug_enabled):
    source_devices = find_matching_source_devices(DEVICE_NAME_MATCH_SUBSTRING)
    if not source_devices:
        print(
            f"No input device whose name contains '{DEVICE_NAME_MATCH_SUBSTRING}' was found.\n"
            f"Run with --list to see device names, or set MOUSE_REMAP_DEVICE_MATCH.",
            file=sys.stderr,
        )
        return 1

    # Sanity-check that the buttons we depend on are present across the grabbed set.
    all_key_codes = set()
    for device in source_devices:
        all_key_codes |= device_key_capabilities(device)
    have_back = any(code in all_key_codes for code in BACK_BUTTON_CODES)
    have_right = ecodes.BTN_RIGHT in all_key_codes
    for device in source_devices:
        print(f"Grabbing: {device.path}  ({device.name})", file=sys.stderr)
    if not have_back:
        print("WARNING: none of the grabbed devices advertise BTN_SIDE/BTN_BACK.", file=sys.stderr)
    if not have_right:
        print("WARNING: none of the grabbed devices advertise BTN_RIGHT.", file=sys.stderr)

    capabilities = build_virtual_device_capabilities(source_devices)
    virtual_device = UInput(capabilities, name=VIRTUAL_DEVICE_NAME)

    event_loop = asyncio.get_event_loop()
    remapper = MouseBackHoldSuperRemapper(
        source_devices, virtual_device, debug_enabled=debug_enabled
    )

    for device in source_devices:
        device.grab()

    stop_event = asyncio.Event()

    def request_stop():
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        event_loop.add_signal_handler(sig, request_stop)

    pump_tasks = [
        asyncio.ensure_future(pump_device_events(device, remapper)) for device in source_devices
    ]

    try:
        await stop_event.wait()
    finally:
        for task in pump_tasks:
            task.cancel()
        remapper.release_all_synthetic_state()
        for device in source_devices:
            try:
                device.ungrab()
            except OSError:
                pass
            device.close()
        virtual_device.close()
    return 0


# --- Diagnostics -------------------------------------------------------------------------------

def list_input_devices():
    print("Input devices (name -> path) and relevant button capabilities:\n")
    for device_path in evdev.list_devices():
        try:
            device = InputDevice(device_path)
        except (PermissionError, OSError) as error:
            print(f"  {device_path}: cannot open ({error})")
            continue
        key_codes = device_key_capabilities(device)
        flags = []
        if ecodes.BTN_LEFT in key_codes:
            flags.append("LEFT")
        if ecodes.BTN_RIGHT in key_codes:
            flags.append("RIGHT")
        if ecodes.BTN_MIDDLE in key_codes:
            flags.append("MIDDLE")
        if ecodes.BTN_SIDE in key_codes:
            flags.append("SIDE(back?)")
        if ecodes.BTN_BACK in key_codes:
            flags.append("BACK")
        if ecodes.BTN_EXTRA in key_codes:
            flags.append("EXTRA(fwd?)")
        buttons = ", ".join(flags) if flags else "(no mouse buttons)"
        print(f"  {device.path}  name='{device.name}'")
        print(f"      buttons: {buttons}")
        device.close()
    print(
        "\nThe device whose name you want to grab goes in MOUSE_REMAP_DEVICE_MATCH "
        f"(default match: '{DEVICE_NAME_MATCH_SUBSTRING}')."
    )


def main():
    args = sys.argv[1:]
    if "--list" in args:
        list_input_devices()
        return 0
    debug_enabled = "--debug" in args
    return asyncio.get_event_loop().run_until_complete(run_remapper(debug_enabled))


if __name__ == "__main__":
    sys.exit(main())
