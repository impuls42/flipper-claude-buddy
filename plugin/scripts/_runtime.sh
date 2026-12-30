# Shared runtime paths for flipper-claude-buddy hook scripts.
# Sourced by the .sh hooks; mirrored in _runtime.py and bridge/config.py.
#
# Runtime files live in a per-user private directory instead of the shared
# /tmp, so no other local process can squat the socket path (and thereby
# answer permission requests on the user's behalf) or forge the pidfile.

flipper_runtime_dir() {
    local d
    if [ -n "${FLIPPER_BRIDGE_RUNTIME_DIR:-}" ]; then
        printf '%s' "${FLIPPER_BRIDGE_RUNTIME_DIR%/}"
    elif d="$(getconf DARWIN_USER_TEMP_DIR 2>/dev/null)" && [ -d "$d" ]; then
        printf '%s' "${d%/}"                 # macOS: /var/folders/../T, mode 700.
        # Asked from the system, not $TMPDIR: sandboxed shells override TMPDIR
        # and would look for the socket in a different directory.
    elif [ -n "${XDG_RUNTIME_DIR:-}" ] && [ -d "${XDG_RUNTIME_DIR}" ]; then
        printf '%s' "${XDG_RUNTIME_DIR%/}"   # Linux: /run/user/<uid>, mode 700
    elif [ -n "${TMPDIR:-}" ]; then
        printf '%s' "${TMPDIR%/}"
    else
        printf '%s' "/tmp"
    fi
}

# Session id from a hook payload on stdin, used as that session's marker file
# name.  Falls back to a shared "legacy" name if the payload has none, so that
# all hooks still agree and no marker is leaked.
flipper_session_id() {
    python3 -c '
import json, re, sys
try:
    sid = json.load(sys.stdin).get("session_id") or ""
except Exception:
    sid = ""
sid = re.sub(r"[^A-Za-z0-9_.-]", "", str(sid))[:64]
print(sid or "legacy")
' 2>/dev/null || echo "legacy"
}

# Record that a session is alive: one marker file per session.
flipper_mark_session() {
    mkdir -p "$SESSIONS_DIR" && touch "$SESSIONS_DIR/$1"
}

# The hooks need an nc with Unix-socket support (-U).  macOS ships one, but a
# GNU netcat from Homebrew earlier in PATH lacks it, and because the hooks
# ignore nc errors every message would be lost silently.
case "${OSTYPE:-}" in
    # No hook reads the reply, and hook stdout goes to Claude, so drop it.
    darwin*) nc() { /usr/bin/nc "$@" >/dev/null; } ;;
esac

FLIPPER_RUNTIME_DIR="$(flipper_runtime_dir)"
SOCKET="${FLIPPER_BRIDGE_SOCKET:-$FLIPPER_RUNTIME_DIR/claude-flipper-bridge.sock}"
PIDFILE="$FLIPPER_RUNTIME_DIR/claude-flipper-bridge.pid"
LOG="$FLIPPER_RUNTIME_DIR/claude-flipper-bridge.log"
# One marker file per live session; see "Session tracking" in on-session-start.sh.
SESSIONS_DIR="$FLIPPER_RUNTIME_DIR/claude-flipper-bridge.sessions"
STATS="$FLIPPER_RUNTIME_DIR/claude-flipper-turn-stats.json"
# Flipper Bridge.app ignores FLIPPER_BRIDGE_RUNTIME_DIR on purpose (it takes no
# settings from outside), so its socket is always in the system's folder.
HELPER_SOCKET="$(getconf DARWIN_USER_TEMP_DIR 2>/dev/null || true)"
HELPER_SOCKET="${HELPER_SOCKET%/}/claude-flipper-helper.sock"
SKIP_FLAG="$FLIPPER_RUNTIME_DIR/claude-flipper-skip-stop.flag"
