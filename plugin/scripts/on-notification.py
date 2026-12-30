#!/usr/bin/env python3
"""Notification hook: forwards relevant Claude Code notifications to Flipper."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from screen import read_payload, send  # noqa: E402


NOTIFY = {"idle_prompt"}  # Claude has been waiting for a while


def main():
    if read_payload().get("notification_type") in NOTIFY:
        # Sound only: the screen already shows what Claude said or asked.
        send("notify", sound="alert", vibro=True)


if __name__ == "__main__":
    main()
