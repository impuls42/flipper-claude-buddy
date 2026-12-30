#!/bin/bash
set -euo pipefail

# SessionStart hook: ensure bridge is running, then notify Flipper.
# Adapted for Claude Code plugin: uses CLAUDE_PLUGIN_ROOT and CLAUDE_PLUGIN_DATA.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$SCRIPT_DIR/_runtime.sh"

# Read hook payload from stdin and extract source for display subtext.
PAYLOAD=$(cat)
SUBTEXT=$(echo "$PAYLOAD" | python3 -c '
import json, sys
SOURCES = {
    "startup": "New session",
    "resume": "Resumed",
    "clear": "After clear",
    "compact": "After compaction",
}
try:
    data = json.load(sys.stdin)
    source = data.get("source") or ""
    label = SOURCES.get(source, "")
    if not label:
        label = (data.get("model") or "")[:21]
    print(label)
except Exception:
    print("")
' 2>/dev/null)

# Session tracking: one marker file per live session; the bridge stops when the
# last one is gone (on-session-end.sh).
#
# Upstream kept a single integer refcount. That is order-dependent, and on a
# restart Claude Code fires the new session's SessionStart BEFORE the old
# session's SessionEnd, whose exit then killed the bridge that had just started.
# So mark this session first, before anything that takes time: an old session
# that ends meanwhile must see that someone still needs the bridge.
SESSION_ID=$(echo "$PAYLOAD" | flipper_session_id)
flipper_mark_session "$SESSION_ID" || true
# Prune markers left behind by sessions that crashed without running their
# SessionEnd hook. Live sessions refresh theirs with every prompt.
find "$SESSIONS_DIR" -type f -mmin +10080 -delete 2>/dev/null || true

PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-.}"
PLUGIN_DATA="${CLAUDE_PLUGIN_DATA:-/tmp/flipper-claude-buddy}"
BRIDGE_DIR="$PLUGIN_ROOT/host-bridge"
VENV_DIR="$PLUGIN_DATA/venv"
MARKER="$VENV_DIR/.installed-hash"
CURRENT_HASH=$(cat "$BRIDGE_DIR/pyproject.toml" "$BRIDGE_DIR"/bridge/*.py 2>/dev/null | md5 -q 2>/dev/null || cat "$BRIDGE_DIR/pyproject.toml" "$BRIDGE_DIR"/bridge/*.py 2>/dev/null | md5sum | cut -d' ' -f1 || echo "none")

# Forward plugin userConfig serial_port to bridge env var
if [ -n "${CLAUDE_PLUGIN_OPTION_serial_port:-}" ]; then
    export FLIPPER_SERIAL_PORT="$CLAUDE_PLUGIN_OPTION_serial_port"
fi

# Forward plugin userConfig transport to bridge env var
if [ -n "${CLAUDE_PLUGIN_OPTION_transport:-}" ]; then
    export FLIPPER_TRANSPORT="$CLAUDE_PLUGIN_OPTION_transport"
fi

# Forward plugin userConfig bluetoothName to bridge env var.
# If not set, fall back to previously auto-detected name from cache.
BT_NAME_CACHE="$PLUGIN_DATA/bt_name"
if [ -n "${CLAUDE_PLUGIN_OPTION_bluetoothName:-}" ]; then
    export FLIPPER_BT_NAME="$CLAUDE_PLUGIN_OPTION_bluetoothName"
elif [ -f "$BT_NAME_CACHE" ]; then
    export FLIPPER_BT_NAME="$(cat "$BT_NAME_CACHE")"
fi

# Bridge and hooks must agree on where the socket lives
export FLIPPER_BRIDGE_RUNTIME_DIR="$FLIPPER_RUNTIME_DIR"

# Pass PLUGIN_DATA to bridge so it can write the BT name cache after hello
export FLIPPER_PLUGIN_DATA="$PLUGIN_DATA"

# Pass current project directory so the bridge can discover .claude/commands/
export FLIPPER_PROJECT_DIR="$(pwd)"

# Skip if no Flipper is connected (unless bridge is already running)
if [ ! -S "$SOCKET" ]; then
    TRANSPORT="${FLIPPER_TRANSPORT:-auto}"
    if [ -n "${FLIPPER_SERIAL_PORT:-}" ]; then
        # Explicit USB port configured — check it exists
        if [ ! -e "$FLIPPER_SERIAL_PORT" ]; then
            exit 0
        fi
    elif [ "$TRANSPORT" = "usb" ]; then
        # USB-only mode — require a USB device (macOS: cu.usbmodem*, Linux: ttyACM*)
        if ! ls /dev/cu.usbmodem* /dev/ttyACM* 1>/dev/null 2>&1; then
            exit 0
        fi
    fi
    # "ble" or "auto" transport: always attempt — BLE cannot be pre-checked from shell
fi

# Versions up to 0.6 kept their files in /tmp. A bridge started by one of them
# is invisible to these hooks and would hold on to the Flipper forever.
OLD_PREFIX="/tmp/claude-flipper-bridge"
if [ "$FLIPPER_RUNTIME_DIR" != "/tmp" ] && [ -O "$OLD_PREFIX.pid" ]; then
    LEGACY_PID=$(cat "$OLD_PREFIX.pid" 2>/dev/null || echo "")
    if [[ "$LEGACY_PID" =~ ^[0-9]+$ ]] && ps -o command= -p "$LEGACY_PID" 2>/dev/null | grep -q -- '-m bridge$'; then
        echo "[bridge] Stopping bridge $LEGACY_PID from an older version..." >&2
        kill "$LEGACY_PID" 2>/dev/null || true
        for i in $(seq 1 30); do
            kill -0 "$LEGACY_PID" 2>/dev/null || break
            sleep 0.1
        done
    fi
    rm -f "$OLD_PREFIX.pid" "$OLD_PREFIX.sock" "$OLD_PREFIX.refcount"
fi

# Clean up stale socket/pid if the bridge process is dead
if [ -S "$SOCKET" ] && [ -f "$PIDFILE" ]; then
    OLD_PID=$(cat "$PIDFILE" 2>/dev/null || echo "")
    INSTALLED_HASH=$(cat "$MARKER" 2>/dev/null || echo "")
    if [ -n "$OLD_PID" ] && kill -0 "$OLD_PID" 2>/dev/null && [ "$INSTALLED_HASH" != "$CURRENT_HASH" ]; then
        echo "[bridge] Bridge code changed; restarting daemon $OLD_PID..." >&2
        kill "$OLD_PID" 2>/dev/null || true
        rm -f "$SOCKET" "$PIDFILE"
        OLD_PID=""
    fi
    if [ -n "$OLD_PID" ] && ! kill -0 "$OLD_PID" 2>/dev/null; then
        echo "[bridge] Cleaning up stale bridge (pid $OLD_PID gone)..." >&2
        rm -f "$SOCKET" "$PIDFILE"
    fi
elif [ -S "$SOCKET" ] && [ ! -f "$PIDFILE" ]; then
    # Socket exists but no pidfile — check if anything is listening
    if ! echo '{}' | nc -w 1 -U "$SOCKET" >/dev/null 2>&1; then
        echo "[bridge] Cleaning up orphaned socket..." >&2
        rm -f "$SOCKET"
    fi
fi

# If the optional macOS app is installed (see mac-helper/), it owns the Flipper
# link and the typing. It quits by itself when no session needs it.
HELPER_APP="$HOME/Applications/Flipper Bridge.app"
if [ -d "$HELPER_APP" ] && [ "${FLIPPER_TRANSPORT:-auto}" = "auto" ]; then
    # Harmless if it is running; -g keeps the current window in front.
    /usr/bin/open -g "$HELPER_APP" >/dev/null 2>&1 || true
    for i in $(seq 1 20); do
        [ -S "$HELPER_SOCKET" ] && break
        sleep 0.1
    done
fi

# Start bridge if not already running
if [ ! -S "$SOCKET" ]; then
    echo "[bridge] Starting flipper bridge..." >&2

    # Create venv if it doesn't exist or any source file changed
    if [ ! -d "$VENV_DIR" ] || [ ! -f "$MARKER" ] || [ "$(cat "$MARKER" 2>/dev/null)" != "$CURRENT_HASH" ]; then
        echo "[bridge] Setting up Python environment..." >&2
        mkdir -p "$PLUGIN_DATA"
        python3 -m venv "$VENV_DIR"
        "$VENV_DIR/bin/pip" install -q --force-reinstall "$BRIDGE_DIR" 2>&1 | tail -1 >&2
        echo "$CURRENT_HASH" > "$MARKER"
    fi

    nohup "$VENV_DIR/bin/python" -m bridge >> "$LOG" 2>&1 &
    echo $! > "$PIDFILE"

    for i in $(seq 1 30); do
        [ -S "$SOCKET" ] && break
        sleep 0.1
    done
fi

if [ ! -S "$SOCKET" ]; then
    echo "[bridge] Socket not available, bridge may have failed. Check $LOG" >&2
    exit 0
fi

# Register the current runner session before Claude connects so input
# targeting is ready as soon as Flipper events arrive.
python3 "$PLUGIN_ROOT/scripts/session-target.py" register_target "$SOCKET" >/dev/null 2>&1 || true

PROJECT_DIR="$(pwd)"
echo "{\"action\":\"claude_connect\",\"project_dir\":\"$PROJECT_DIR\"}" \
    | nc -U "$SOCKET" 2>/dev/null || true

# Match the "Claude Code / Connected" notification shown when the Flipper
# first connects to the bridge, so every new session gives the same clear
# cue. Source info (New session / Resumed / After clear / …) replaces the
# generic "Connected" subtext when available.
SUBTEXT_DISPLAY="${SUBTEXT:-Connected}"
echo "{\"action\":\"notify\",\"sound\":\"connect\",\"vibro\":true,\"text\":\"Claude Code\",\"subtext\":\"$SUBTEXT_DISPLAY\"}" \
    | nc -U "$SOCKET" 2>/dev/null || true

exit 0
