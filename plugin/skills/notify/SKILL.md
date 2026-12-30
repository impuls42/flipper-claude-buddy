---
name: flipper-notify
description: Send a custom sound, vibration, and text notification to the Flipper Zero via the flipper-claude-buddy bridge daemon (requires the bridge to be running).
allowed-tools: Bash
---

# Flipper Zero Notify

Send a notification to the connected Flipper Zero via the host bridge daemon.

The bridge listens on a Unix socket in the **per-user runtime directory**
(not `/tmp`, so no other local process can impersonate it). Resolve the path
first — every example below starts with this line:

```bash
DIR="${FLIPPER_BRIDGE_RUNTIME_DIR:-$(getconf DARWIN_USER_TEMP_DIR 2>/dev/null || echo "${XDG_RUNTIME_DIR:-${TMPDIR:-/tmp}}")}"
SOCK="${FLIPPER_BRIDGE_SOCKET:-${DIR%/}/claude-flipper-bridge.sock}"
```

## Notify (sound + vibration + two-line text)

```bash
DIR="${FLIPPER_BRIDGE_RUNTIME_DIR:-$(getconf DARWIN_USER_TEMP_DIR 2>/dev/null || echo "${XDG_RUNTIME_DIR:-${TMPDIR:-/tmp}}")}"
SOCK="${FLIPPER_BRIDGE_SOCKET:-${DIR%/}/claude-flipper-bridge.sock}"
echo '{"action":"notify","sound":"SOUND","vibro":VIBRO,"text":"TITLE","subtext":"SUBTITLE"}' \
  | /usr/bin/nc -U "$SOCK"
```

- `SOUND` — one of the sound names below
- `VIBRO` — `true` to vibrate, `false` for silent
- `TITLE` — up to 20 characters; omit or leave empty if not needed
- `SUBTITLE` — a sentence or two, up to 300 characters; about 80 fit on the screen, longer text scrolls

## Sound reference

| Sound | Description |
|---|---|
| `success` | Ascending C5-E5-G5 chime + green flash |
| `error` | Low double beep G4-G4 + red flash |
| `alert` | Single E5 blip + cyan flash |
| `ready` | Ascending C5-E5-G5 + cyan flash |
| `connect` | Startup chord C5-E5-G5-C6 + green solid (persistent) |
| `disconnect` | Shutdown chord C6-G5-E5-C5 + red flash |
| `interrupt` | Descending E5-C5 + yellow solid (persistent) |
| `session_end` | Descending C6-G5-E5-C5 + yellow flash |
| `led_working` | Blue solid LED, no sound (persistent) |
| `led_off` | Turn LED off, no sound |
| `voice_start` | High ding A5 + red blink (persistent) |
| `voice_start_led` | Red blink only, no sound (persistent) |
| `voice_stop` | Low dong C5 + red flash then LED off |
| `voice_stop_quiet` | LED reset only, no sound |

## Examples

Task completed:
```bash
DIR="${FLIPPER_BRIDGE_RUNTIME_DIR:-$(getconf DARWIN_USER_TEMP_DIR 2>/dev/null || echo "${XDG_RUNTIME_DIR:-${TMPDIR:-/tmp}}")}"
SOCK="${FLIPPER_BRIDGE_SOCKET:-${DIR%/}/claude-flipper-bridge.sock}"
echo '{"action":"notify","sound":"success","vibro":true,"text":"Done","subtext":"Tests passed"}' \
  | /usr/bin/nc -U "$SOCK"
```

Error occurred:
```bash
DIR="${FLIPPER_BRIDGE_RUNTIME_DIR:-$(getconf DARWIN_USER_TEMP_DIR 2>/dev/null || echo "${XDG_RUNTIME_DIR:-${TMPDIR:-/tmp}}")}"
SOCK="${FLIPPER_BRIDGE_SOCKET:-${DIR%/}/claude-flipper-bridge.sock}"
echo '{"action":"notify","sound":"error","vibro":true,"text":"Build failed","subtext":""}' \
  | /usr/bin/nc -U "$SOCK"
```

Silent status update:
```bash
DIR="${FLIPPER_BRIDGE_RUNTIME_DIR:-$(getconf DARWIN_USER_TEMP_DIR 2>/dev/null || echo "${XDG_RUNTIME_DIR:-${TMPDIR:-/tmp}}")}"
SOCK="${FLIPPER_BRIDGE_SOCKET:-${DIR%/}/claude-flipper-bridge.sock}"
echo '{"action":"notify","sound":"alert","vibro":false,"text":"Thinking...","subtext":""}' \
  | /usr/bin/nc -U "$SOCK"
```

## Rules

- Say what happened, not only that something did: "Build failed" / "daemon.py line 42: missing import"
- Write valid JSON: escape quotes and backslashes in the text, and do not break lines
- Use `success` for completions, `error` for failures, `alert` for information
- Use `vibro: true` for important notifications that need immediate attention
- Sounds marked "persistent" leave the LED on until the next notification resets it
- If the bridge is not running, `nc` will exit silently with no error shown to the user
