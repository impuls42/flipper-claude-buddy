#!/bin/bash
set -euo pipefail

# StopFailure hook: notify Flipper when a turn ends with an API error.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$SCRIPT_DIR/_runtime.sh"

if [ ! -S "$SOCKET" ]; then
    exit 0
fi

python3 "$SCRIPT_DIR/screen.py" stop-failure >/dev/null 2>&1 || true

exit 0
