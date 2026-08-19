#!/usr/bin/env python3
"""Compatibility entry point for RelayLink Mark-II V2."""
from relaylink_panel import Framebuffer, RackPanel, load_config, main

__all__ = ["Framebuffer", "RackPanel", "load_config", "main"]

if __name__ == "__main__":
    main()
