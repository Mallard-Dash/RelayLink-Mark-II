#!/usr/bin/env python3
"""Legacy path forwarding to the current RelayLink Mark-II V2 application."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from relaylink_panel import main

if __name__ == "__main__":
    main()
