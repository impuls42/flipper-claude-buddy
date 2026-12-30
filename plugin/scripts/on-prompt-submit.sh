#!/bin/bash
set -euo pipefail

# UserPromptSubmit hook: show on the Flipper what Claude was asked to do

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$SCRIPT_DIR/_runtime.sh"

PAYLOAD=$(cat)

# Keep this session's marker fresh, so on-session-start.sh does not take a
# long-running session for a crashed one.
flipper_mark_session "$(echo "$PAYLOAD" | flipper_session_id)" || true

if [ ! -S "$SOCKET" ]; then
    exit 0
fi

# Refresh the active input target from the session that just submitted a prompt.
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/session-target.py" register_target "$SOCKET" >/dev/null 2>&1 || true

# Left behind if the last turn was interrupted
rm -f "$SKIP_FLAG"

echo "$PAYLOAD" | python3 "$SCRIPT_DIR/screen.py" prompt >/dev/null 2>&1 &

exit 0
