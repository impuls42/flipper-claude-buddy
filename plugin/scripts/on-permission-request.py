#!/usr/bin/env python3
"""PermissionRequest hook: shows permission request on Flipper, waits for user decision."""

import json
import os
import socket
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _runtime import SOCKET_PATH  # noqa: E402
from screen import DETAIL_MAX, STARTED, call_key, permission  # noqa: E402

TIMEOUT = 60  # seconds to wait for user decision on Flipper


def send_to_bridge(request: dict) -> dict:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(TIMEOUT)
    s.connect(SOCKET_PATH)
    s.sendall(json.dumps({"action": "permission_request", **request}).encode())
    s.shutdown(socket.SHUT_WR)
    resp = s.recv(4096)
    s.close()
    return json.loads(resp.decode())


def main():
    if not os.path.exists(SOCKET_PATH):
        # Bridge not running — fall back to normal permission dialog
        sys.exit(1)

    try:
        hook_input = json.loads(sys.stdin.read())
    except (json.JSONDecodeError, EOFError):
        sys.exit(1)

    tool_name_raw = hook_input.get("tool_name", "Unknown")
    tool_input = hook_input.get("tool_input", {})

    if tool_name_raw == "AskUserQuestion":
        # Needs an answer, not a yes or no.  screen.py shows the question.
        sys.exit(0)

    title, detail, about = permission(tool_name_raw, tool_input, hook_input.get("mcp_server"))

    try:
        result = send_to_bridge({
            "tool": title, "detail": detail[:DETAIL_MAX], "length": len(detail), "about": about[:DETAIL_MAX],
            "key": call_key(hook_input), "session": str(hook_input.get("session_id") or ""),
            "agent": str(hook_input.get("agent_id") or ""), "at": STARTED,
        })
    except Exception:
        # Bridge error — fall back to normal permission dialog
        sys.exit(1)

    status = result.get("status")

    # Dismissed on Flipper — defer to Claude's normal permission dialog
    if status == "ask":
        print(json.dumps({
            "hookSpecificOutput": {
                "hookEventName": "PermissionRequest",
                "decision": {"behavior": "ask"},
            }
        }))
        sys.exit(0)

    # Only act on explicit user decisions from Flipper
    if status != "ok":
        # no_flipper, timeout, busy, error — fall back to normal dialog
        sys.exit(1)

    allowed = result.get("allowed", False)

    # "Always" is deliberately treated as a one-time allow.  Returning
    # updatedPermissions would save a standing rule in Claude Code's settings,
    # and the Flipper's screen is too small to decide that.
    if allowed:
        decision = {"behavior": "allow"}
        output = {
            "hookSpecificOutput": {
                "hookEventName": "PermissionRequest",
                "decision": decision,
            }
        }
    else:
        output = {
            "hookSpecificOutput": {
                "hookEventName": "PermissionRequest",
                "decision": {"behavior": "deny", "message": "Denied on Flipper"},
            }
        }

    print(json.dumps(output))
    sys.exit(0)


if __name__ == "__main__":
    main()
