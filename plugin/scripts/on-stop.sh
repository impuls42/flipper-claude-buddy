#!/bin/bash
set -euo pipefail

# Stop hook: notify Flipper when Claude finishes a turn: show its answer or question

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$SCRIPT_DIR/_runtime.sh"

if [ ! -S "$SOCKET" ]; then
    exit 0
fi

# Skip "Turn complete" if a direct Flipper notify was sent this turn
if [ -f "$SKIP_FLAG" ]; then
    rm -f "$SKIP_FLAG"
    exit 0
fi

# Read hook payload from stdin
PAYLOAD=$(cat)

echo "$PAYLOAD" | python3 "$SCRIPT_DIR/screen.py" stop >/dev/null 2>&1 &

exit 0
