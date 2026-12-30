#!/bin/bash

# SessionEnd hook: notify Flipper of disconnect, then stop the bridge
# when the last session ends (reference-counted).

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$SCRIPT_DIR/_runtime.sh"

# Read hook payload from stdin and extract the session end reason.
PAYLOAD=$(cat)
REASON=$(echo "$PAYLOAD" | python3 -c '
import json, sys
REASONS = {
    "clear": "Cleared",
    "resume": "Switched session",
    "logout": "Logged out",
    "prompt_input_exit": "User exited",
    "bypass_permissions_disabled": "Bypass perms off",
    "other": "Disconnected",
}
try:
    data = json.load(sys.stdin)
    raw = data.get("reason") or ""
    print(REASONS.get(raw, raw or "Disconnected")[:21])
except Exception:
    print("Disconnected")
' 2>/dev/null)
RAW_REASON=$(echo "$PAYLOAD" | python3 -c 'import json, sys; print(json.load(sys.stdin).get("reason") or "")' 2>/dev/null)

# Remove this session's marker, then count what remains.
SESSION_ID=$(echo "$PAYLOAD" | flipper_session_id)

rm -f "$SESSIONS_DIR/$SESSION_ID"
# Nobody waits for this session's approval requests any more
[ -S "$SOCKET" ] && echo "$PAYLOAD" | python3 "$SCRIPT_DIR/screen.py" session-end >/dev/null 2>&1
live_sessions() { ls -1 "$SESSIONS_DIR" 2>/dev/null | wc -l | tr -d ' '; }
COUNT=$(live_sessions)

# /clear and /resume end this session but start a new one in the same Claude
# process right away (its SessionStart re-increments the count): keep the bridge.
# Killing it races that restart — SessionStart sees the dying bridge's socket and
# skips starting a new one — and over BLE the restart would also have to re-scan.
case "$RAW_REASON" in clear|resume) exit 0 ;; esac

if [ -S "$SOCKET" ]; then
    python3 "${CLAUDE_PLUGIN_ROOT}/scripts/session-target.py" release_target "$SOCKET" >/dev/null 2>&1 || true
    echo '{"action":"claude_disconnect"}' \
        | nc -U "$SOCKET" 2>/dev/null || true
fi

# Only stop bridge when last session ends
if [ "$COUNT" -le 0 ]; then
    if [ -S "$SOCKET" ]; then
        echo "{\"action\":\"notify\",\"sound\":\"session_end\",\"vibro\":true,\"text\":\"Session End\",\"subtext\":\"$REASON\"}" \
            | nc -U "$SOCKET" 2>/dev/null || true
        # Give bridge time to deliver the message to Flipper
        sleep 0.5
    fi

    # A session may have started while the message was being delivered. It found
    # the bridge running and relies on it, so leave it alone.
    if [ "$(live_sessions)" -gt 0 ]; then exit 0; fi

    if [ -f "$PIDFILE" ]; then
        PID=$(cat "$PIDFILE")
        if kill -0 "$PID" 2>/dev/null; then
            kill "$PID"
        fi
        # The bridge needs a moment to shut down. Without its socket, a session
        # that starts now launches a new one instead of relying on this one.
        rm -f "$PIDFILE" "$SOCKET"
    fi
    rmdir "$SESSIONS_DIR" 2>/dev/null || true
fi

exit 0
