# back-m1-m2-move-resize-windows-ubuntu

**One-handed window move & resize on Ubuntu (X11 / GNOME), driven entirely from the mouse.**

Hold your mouse's **back** button and drag with the **left** button to *move* a window, or the
**right** button to *resize* it — from anywhere on the window. No keyboard, no title-bar aiming.
It's built to mirror a Windows power-toy workflow so you don't switch mental models between OSes.

| You do | Result |
|---|---|
| Hold **back** + **left**-drag | **Move** the window under the cursor |
| Hold **back** + **right**-drag | **Resize** the window under the cursor |
| Quick **back** tap (no drag) | Normal **Back** action |
| Hold **back** > 0.5s, release, no click | Nothing (back is suppressed) |
| Anything when back isn't held | Completely unchanged |

It works by leaning on a feature GNOME already has — *hold the window-modifier (`Super` by default)
and drag to move/resize* — and translating your mouse's back button into that modifier, with the
right button remapped to middle (GNOME's resize button).

---

## How it works (one paragraph)

GNOME/mutter lets you move a window by holding `Super` and left-dragging, and resize it by holding
`Super` and middle-dragging (`org.gnome.desktop.wm.preferences mouse-button-modifier`, default
`<Super>`). This tool runs a small daemon that grabs your physical mouse at the **evdev** layer
(below X), and re-emits its events through virtual `uinput` devices. While the back button is held,
it synthesizes `Super` the instant you press left/right, and turns right→middle so right-drag
resizes. On release it tidies up so nothing sticks. Because it operates below X, the synthetic
`Super` is seen by GNOME as a real key, and your normal keyboard `Super` is untouched.

---

## Requirements

- Ubuntu (built and tested on **22.04**, X11 session, GNOME).
- `python3-evdev` and (for setup) `evtest`. The installer pulls in `python3-evdev` for you.
- GNOME's `mouse-button-modifier` left at its default `<Super>`. Check with:
  ```bash
  gsettings get org.gnome.desktop.wm.preferences mouse-button-modifier   # expect '<Super>'
  ```

> **Wayland note:** this targets **X11**. The evdev/uinput layer is display-server agnostic, but the
> move/resize gesture itself relies on GNOME's modifier-drag, which behaves differently under
> Wayland. Verify on your session before relying on it.

---

## Quick install

```bash
git clone https://github.com/RandyHaylor/back-m1-m2-move-resize-windows-ubuntu.git
cd back-m1-m2-move-resize-windows-ubuntu

# 1. Find your mouse's device name (see next section), then install with a matching substring:
sudo ./install.sh "impact"          # e.g. an ASUS ROG STRIX IMPACT II
# optional 2nd arg overrides the back-tap cutoff seconds:  sudo ./install.sh "impact" 0.5

# 2. Reboot (or unplug/replug the mouse) once, so the udev rule + group membership fully apply.
```

The installer creates a dedicated, unprivileged `mouseremap` system account (member of the `input`
group), a udev rule giving that group access to `/dev/uinput`, copies the daemon to
`/usr/local/lib/`, and enables a systemd service. Check it:

```bash
systemctl status mouse-back-hold-super-remap.service
journalctl -u mouse-back-hold-super-remap.service -f
```

Uninstall: `sudo ./uninstall.sh` (add `--purge` to also remove the user and udev rule).

---

## Finding your mouse (one time)

Mice differ: the "back" button is usually `BTN_SIDE` but sometimes `BTN_BACK`, and gaming mice split
buttons across several HID interfaces. Two helpers (run as root) make this painless:

```bash
# List devices and which buttons each exposes:
sudo python3 mouse_back_hold_super_remap.py --list

# Or watch which device node + button fires as you click each button:
sudo python3 which_device_emits_buttons_diagnostic.py
```

Pick a unique substring of your mouse's **name** (case-insensitive) and pass it to `install.sh`, or
set `MOUSE_REMAP_DEVICE_MATCH`. The daemon auto-selects only the matching node(s) that actually
expose mouse buttons (so it ignores the keyboard/consumer-control interfaces some mice present).

---

## Try it before installing (foreground)

```bash
# Watch every decision it makes; Ctrl-C to stop (it releases everything cleanly on exit):
sudo MOUSE_REMAP_DEVICE_MATCH="impact" python3 mouse_back_hold_super_remap.py --debug
```

Then: hold back + left-drag a window (moves), hold back + right-drag (resizes), quick back tap
(Back). Your **keyboard is never grabbed**, so if anything ever feels off you can always stop the
daemon from the keyboard (`Ctrl-C`, or `sudo pkill -f mouse_back_hold_super_remap`).

---

## Configuration

| Env var | Default | Meaning |
|---|---|---|
| `MOUSE_REMAP_DEVICE_MATCH` | `impact` | case-insensitive substring of the mouse's device name to grab |
| `MOUSE_REMAP_BACK_TAP_MAX_SECONDS` | `0.5` | back released with no drag within this time → Back; longer → suppressed |

There is **no arming delay** — the move/resize combo engages the instant you press left/right while
back is held. The cutoff above only decides whether a *click-less* back hold counts as a tap.

For the installed service, pass overrides to `install.sh` (which writes a systemd drop-in), or edit
`/etc/systemd/system/mouse-back-hold-super-remap.service.d/override.conf` and
`sudo systemctl daemon-reload && sudo systemctl restart mouse-back-hold-super-remap.service`.

---

## Troubleshooting

- **Nothing happens on back+drag** — confirm GNOME's modifier works first: hold the *keyboard*
  `Super` and left-drag a window. If that doesn't move it, the issue is GNOME config, not this tool.
- **Wrong/!no device grabbed** — re-run `--list` and fix `MOUSE_REMAP_DEVICE_MATCH`.
- **Permission denied on /dev/uinput or the mouse** — you didn't reboot/replug after install, or the
  `mouseremap` account isn't in `input` yet. Re-run the installer and reboot.
- **A modifier ever feels stuck** — stop the daemon (it releases Super/buttons on exit). As a last
  resort on X11: `xdotool keyup Super_L`.

---

## Challenges overcome (a short field report)

Getting this right surfaced several non-obvious Linux input details, captured here so the next person
(or the next mouse) has it easier:

1. **You must grab the device, which means re-emitting everything.** To suppress the back button's
   normal action and turn right→middle, the daemon takes an *exclusive* grab (`EVIOCGRAB`) of the
   mouse and forwards every event through a virtual `uinput` device. There's no "intercept just these
   two buttons" shortcut at this layer — grab is all-or-nothing.

2. **The "back" button code and node aren't guaranteed.** On the test mouse it was `BTN_SIDE` on the
   main pointer node, but other mice use `BTN_BACK` and/or expose buttons on a secondary HID
   interface. Discovery therefore matches by name **and** requires an actual pointer button, and the
   `--list` / button-watch diagnostics exist precisely to find this per-mouse.

3. **A coexisting remapper (keyd) was a red herring — until it wasn't.** The machine ran `keyd`,
   which creates its own virtual keyboard/pointer. It turned out keyd was *ignoring* the mouse, so a
   direct grab of the raw node was correct — but confirming that took watching which node actually
   delivered clicks.

4. **The clean-but-wrong rewrite: don't over-emulate.** An attempt to emit the synthetic `Super` from
   a *second, keyboard-only* virtual device (mirroring how keyd separates keyboard and pointer)
   backfired here: it left the left button and `Super` latching/stuck and made the desktop
   unusable. The simpler single virtual device — emitting `Super`, the buttons, and movement together
   — proved both correct and robust on this stack. Lesson: more emulation surface = more ways to
   strand state.

5. **Latency vs. intent.** The first design used a hold *threshold* before the combo could arm, which
   added a perceptible wait. The final design arms **instantly** (the combo is live the moment back is
   held) and uses the 0.5s purely as a release-time rule for whether a click-less back press still
   counts as a tap. Decoupling those two uses of "time" removed the lag while keeping "don't fire
   back if I held it."

6. **Fail safe, always.** Synthetic key/button state can strand if a process dies mid-gesture, which
   is genuinely disruptive (a stuck `Super` can lock you out of your desktop). The daemon releases all
   synthetic state on exit, and — by design — never grabs the keyboard, so you can always recover from
   the keyboard without a reboot.

---

## License

MIT — see [LICENSE](LICENSE).
