#!/usr/bin/env python3
"""Elicitation hook: notifies Flipper when Claude asks the user for input."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from screen import first, read_payload, send  # noqa: E402


def main():
    data = read_payload()
    send("notify", "Input needed", first(data, "message", "mcp_server_name"), sound="alert", vibro=True)


if __name__ == "__main__":
    main()
