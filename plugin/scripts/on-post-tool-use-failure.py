#!/usr/bin/env python3
"""PostToolUseFailure hook: plays an error sound on the Flipper when a tool call fails."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from screen import call_key, failure, read_payload, send  # noqa: E402


def main():
    data = read_payload()
    title, body = failure(str(data.get("tool_name") or ""), data.get("tool_input") or {}, str(data.get("error") or ""))
    send("notify", title, body, sound="error", vibro=True, key=call_key(data))


if __name__ == "__main__":
    main()
