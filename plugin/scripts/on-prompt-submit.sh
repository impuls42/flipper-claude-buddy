#!/bin/bash
set -euo pipefail

# UserPromptSubmit hook: show "Thinking..." on Flipper when user sends a prompt

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$SCRIPT_DIR/_runtime.sh"

# Keep this session's marker fresh, so on-session-start.sh does not take a
# long-running session for a crashed one.
flipper_mark_session "$(flipper_session_id)" || true

if [ ! -S "$SOCKET" ]; then
    exit 0
fi

# Refresh the active input target from the session that just submitted a prompt.
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/session-target.py" register_target "$SOCKET" >/dev/null 2>&1 || true

echo '{"action":"display","text":"Thinking...","subtext":""}' \
    | nc -U "$SOCKET" 2>/dev/null &

exit 0
