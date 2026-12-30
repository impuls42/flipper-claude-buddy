#!/usr/bin/env python3
"""PreCompact hook: start cyan LED blink on Flipper while context is being compacted."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from screen import send  # noqa: E402


def main():
    send("notify", "Compacting", "Summarizing the conversation so far", sound="led_compact", vibro=False)


if __name__ == "__main__":
    main()
