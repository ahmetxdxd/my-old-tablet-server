#!/usr/bin/env python3
"""My Tablet Server - the PC app's entry point (Linux and Windows run this same file)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

from mytablet.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
