#!/usr/bin/env python3
"""PostToolUse hook: plays a per-tool sound on the Flipper after each tool call."""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _runtime import SOCKET_PATH, SKIP_STOP_FLAG  # noqa: E402
from screen import call_key, send  # noqa: E402

# Map tool names (or prefixes) to sound names.
# Evaluated in order — first match wins.
TOOL_SOUNDS = [
    ({"Edit", "Write", "NotebookEdit"},         "enter"),   # file write: soft blip
    ({"Bash"},                                   "cmd"),     # shell command: confirm tone
    ({"WebFetch", "WebSearch"},                  "alert"),   # network: attention tone
    ({"Read"},                                   "enter"),   # read-only: soft blip
    ({"Glob", "Grep"},                           None),   # read-only: soft blip
]


def sound_for_tool(tool_name: str) -> str | None:
    for tools, sound in TOOL_SOUNDS:
        if tool_name in tools:
            return sound
    return None  # unknown tools: silent


def main():
    if not os.path.exists(SOCKET_PATH):
        sys.exit(0)

    try:
        hook_input = json.loads(sys.stdin.read())
    except (json.JSONDecodeError, EOFError):
        sys.exit(0)

    tool_name = hook_input.get("tool_name", "")
    key = call_key(hook_input)

    # Skip notification for Bash commands that write to the Flipper socket directly
    # (e.g. the flipper-notify skill) — they already set their own display.
    # Also flag the stop hook to skip "Turn complete" for this turn.
    if tool_name == "Bash":
        cmd = hook_input.get("tool_input", {}).get("command", "")
        # The skill builds the path from a variable, so match the file name.
        if os.path.basename(SOCKET_PATH) in cmd:
            try:
                open(SKIP_STOP_FLAG, "w").close()
            except Exception:
                pass
            send("tool_done", key=key)
            sys.exit(0)

    # Also without a sound: the bridge has to know if this was waiting for an
    # approval.  No text: the screen already shows the step (see PreToolUse).
    send("tool_done", key=key, sound=sound_for_tool(tool_name) or "")
    sys.exit(0)


if __name__ == "__main__":
    main()
