"""The small differences between Linux and Windows that more than one module needs."""

import os
import sys

IS_WINDOWS = os.name == "nt"

# Console programs on Windows (ping, arp, tasklist, netsh, schtasks...) write in the OEM code page
# (cp857 on a Turkish Windows), not the ANSI one Python would guess. A byte that still does not
# decode is replaced: a stray character must not crash a metrics thread.
TEXT = {"text": True, "encoding": "oem" if IS_WINDOWS else None, "errors": "replace"}


def safe_console():
    """Printing never fails on a Windows console or pipe that cannot show a character (emoji, accented letters)."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
