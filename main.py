#!/usr/bin/env python3
"""RomiGrab 🦊 — startup file for Python hosting panels.

Set the panel startup file to main.py. Secrets come from environment
variables only (see .env.example); never hard-code them here.
"""
from romigrab.app import main

if __name__ == "__main__":
    raise SystemExit(main())
