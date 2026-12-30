# Flipper Claude Code Buddy

Turn your Flipper Zero into a physical companion for Claude Code. Get tactile feedback for every AI action — feel the difference between a completed task, an error, and an approval request — and control Claude with real buttons instead of typing.

> Supports macOS and Linux. Windows is not tested.

## What it does

**You feel what Claude is doing.**
Every significant event triggers a distinct sound and vibration pattern on your Flipper, so you always know Claude's status even when you're not looking at the screen.

**You read what Claude is doing.**
The screen shows the current step in plain words, what Claude writes, and at the end its answer or its question to you. Approval requests show the real command. Long text scrolls by itself, or with **Up** and **Down**.

**You control Claude with physical buttons.**
Interrupt a runaway task, submit a prompt, trigger voice dictation, or open the slash command menu — all without touching the keyboard.

## Two modes

Claude Buddy runs in one of two modes, switchable from the on-device menu (long-press **Right → MENU**, then the top row):

- **Claude Code (USB/BLE)** (default) — talks to Claude Code in the terminal via the companion plugin and Python host bridge. USB or BLE. Full keystroke forwarding: Enter, Esc, voice dictation, slash-command menu, etc.
- **Claude Desktop (BLE)** — talks directly to the Claude Desktop app over BLE using Anthropic's [Hardware Buddy](https://github.com/anthropics/claude-desktop-buddy) protocol (Nordic UART Service). No plugin, no host bridge. The Flipper shows live status from Claude Desktop (running sessions, token counts, recent transcript) and lets you Allow / Deny permission prompts right from the device.

### Enabling Hardware Buddy mode in Claude Desktop

1. On the Flipper, switch to **Claude Desktop (BLE)** in the info menu.
2. In the Claude Desktop app: **Help → Troubleshooting → Enable Developer Mode**.
3. Open **Developer → Open Hardware Buddy** and pick your Flipper from the scan list. macOS will prompt for Bluetooth permission the first time.

Once paired, Claude Desktop auto-reconnects whenever both sides are online.

## Buttons

| Button | Action |
|--------|--------|
| UP | Start / stop voice dictation; scrolls up while a long text is not at its top |
| UP (hold) | Hold Space for voice input |
| LEFT | Interrupt Claude (Esc) |
| LEFT (hold) | Send Ctrl+C |
| RIGHT | Open slash command menu |
| RIGHT (hold) | Open menu |
| OK | Submit Enter (⏎) |
| OK (hold) | Type "yes" and submit |
| DOWN | Send Down arrow (↓); scrolls down while a long text is not at its end |
| DOWN (hold) | Toggle mute |
| BACK | Send Backspace (⌫) |
| BACK (hold) | Exit |

If Claude needs **Command+Enter** to send (for example because Enter starts a new line), hold **Right → MENU** and switch **OK sends: Enter** to **OK sends: Cmd+Enter**. It also applies to holding OK. On Linux this sends Ctrl+Enter.

## Setup

### 1. Install the Flipper app

Download `claude_buddy.fap` from the [latest release](../../releases/latest) and copy it to your Flipper Zero:

- **Via qFlipper:** SD Card → `apps/USB/` → drag and drop
- **Via SD card:** copy to `apps/USB/` directly

### 2. Install the Claude Code plugin

> **Requires Python 3.10 or higher.** If you're on an older system Python, upgrade first (e.g. via [pyenv](https://github.com/pyenv/pyenv) or [python.org](https://www.python.org/downloads/)), then reinstall the plugin.
>
> **Requires Claude Code 2.1.335 or later** (`claude --version`) for the texts on the screen.

```bash
claude plugin marketplace add jxw1102/flipper-claude-buddy
claude plugin install flipper-claude-buddy@flipper-claude-buddy
```

Claude Code will ask for your connection preference (`auto`, `usb`, or `ble`). Leave everything else empty for auto-detect.

The plugin starts automatically with every Claude Code session and stops when you close it.

### 3. Launch Claude Buddy on your Flipper

Go to **Applications → USB → Claude Buddy**. You'll hear the startup fanfare when the connection is established.

## Connection

Connects over USB (plug-and-play) or Bluetooth LE — whichever is available. USB is preferred when the cable is plugged in; it falls back to BLE automatically.

**macOS — First-time Bluetooth pairing:** on first BLE connection macOS will pair with the Flipper. Accept the pairing prompt on both sides. If the connection fails after a firmware flash or factory reset, remove the Flipper from System Settings → Bluetooth and let it re-pair.

**Linux — First-time Bluetooth pairing:** BlueZ does not pair on its own (the adapter is usually `Pairable: no`), so the bridge log shows `failed to discover services, device disconnected` on every attempt. Pair once by hand with the app open on the Flipper and the bridge stopped or on USB, since its BLE retries cut the pairing short. The Flipper shows a 6-digit PIN that you type on the PC, so run `bluetoothctl` interactively: a one-shot `bluetoothctl pair <MAC>` has no agent to ask for the PIN and fails with `AuthenticationFailed`.
```
$ bluetoothctl
[bluetooth]# pairable on
[bluetooth]# agent KeyboardDisplay
[bluetooth]# default-agent
[bluetooth]# pair 80:E1:XX:XX:XX:XX     # MAC from the bridge log line "BT: found Flipper …"
[agent] Enter passkey (number in 0-999999): <PIN shown on the Flipper>
[bluetooth]# trust 80:E1:XX:XX:XX:XX
[bluetooth]# pairable off
```
After a firmware flash or factory reset, `bluetoothctl remove <MAC>` and pair again.

**macOS — Bluetooth permission:** Terminal (or your terminal app) must have Bluetooth access. Grant it in System Settings → Privacy & Security → Bluetooth.

**macOS — Accessibility permission (required for keystroke forwarding):** Flipper button presses are delivered to your terminal via AppleScript (`osascript`), which needs Accessibility permission. Grant it in System Settings → Privacy & Security → Accessibility and toggle on your terminal app (Terminal, iTerm2, WezTerm, Alacritty, Ghostty, etc.). Without this, the Flipper will see Claude's status (e.g. "thinking...") but pressing OK, LEFT, RIGHT, etc. will do nothing. If your terminal doesn't prompt automatically, add it manually. The bridge log will show `osascript is not allowed to send keystrokes` when this permission is missing. Voice dictation (UP) also depends on this.

**Linux — USB:** Flipper appears as `/dev/ttyACM*`. No additional drivers needed. If you get a permission error, add your user to the `dialout` group:
```bash
sudo usermod -aG dialout $USER  # log out and back in to apply
```

**Linux — Keystroke forwarding:** Flipper button presses are forwarded to your terminal via `xdotool` (X11 only). Install it if needed:
```bash
sudo apt install xdotool
```
Wayland is not yet supported for keystroke forwarding.

**Linux — BLE:** BLE transport works via BlueZ. Make sure BlueZ is installed and running:
```bash
sudo apt install bluetooth bluez
sudo systemctl enable --now bluetooth
sudo usermod -aG bluetooth $USER  # log out and back in to apply
```

## Troubleshooting

| Problem | Fix |
|---|---|
| Flipper not found over USB (macOS) | Make sure no other app (qFlipper, Chrome serial, etc.) is using the port. If it still fails, set `FLIPPER_SERIAL_PORT=/dev/cu.usbmodemXXX` explicitly. |
| Flipper not found over USB (Linux) | Check `ls /dev/ttyACM*` — if empty, try a different USB cable. If the port exists but access is denied, run `sudo usermod -aG dialout $USER` and log out/in. Set `FLIPPER_SERIAL_PORT=/dev/ttyACMX` explicitly if needed. |
| Flipper not found over BLE | Make sure Bluetooth is on and the app is running on the Flipper |
| No sound on task complete | Check the bridge log: `cat "${TMPDIR:-/tmp}/claude-flipper-bridge.log"` (macOS) or `cat "${XDG_RUNTIME_DIR:-/tmp}/claude-flipper-bridge.log"` (Linux) |
| Buttons do nothing / `osascript is not allowed to send keystrokes` in log (macOS) | Grant your terminal app Accessibility permission in System Settings → Privacy & Security → Accessibility. Terminals like WezTerm, Alacritty, or Ghostty often don't prompt automatically — add them manually. |

## Support

If you find this useful, consider [buying me a coffee](https://ko-fi.com/jxw1102).

## License

MIT — see [LICENSE](LICENSE).
