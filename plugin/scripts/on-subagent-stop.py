#!/usr/bin/env python3
"""SubagentStop hook: play distinct tone and show agent result snippet on Flipper."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from screen import plain, read_payload, send  # noqa: E402


def main():
    data = read_payload()
    # Claude Code's own helpers (such as prompt suggestions) have no type
    if not data.get("agent_type"):
        return
    said = plain(data.get("last_assistant_message"))
    # alert: single blip + cyan flash, does NOT clear the working indicator
    send("notify", "Subagent done", said or str(data["agent_type"]), sound="alert", vibro=False,
         session=str(data.get("session_id") or ""), agent=str(data.get("agent_id") or ""))


if __name__ == "__main__":
    main()
