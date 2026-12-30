#!/usr/bin/env python3
"""PostCompact hook: stop cyan LED blink on Flipper after context compaction finishes."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from screen import send  # noqa: E402


def main():
    send("notify", "Compacted", "Claude continues with a summary", sound="compact_done", vibro=False)


if __name__ == "__main__":
    main()
