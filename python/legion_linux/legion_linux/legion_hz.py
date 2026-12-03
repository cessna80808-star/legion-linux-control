#!/usr/bin/python3
"""Change the built-in panel refresh rate, e.g. from a keyboard shortcut.

    legion_hz.py toggle    # highest refresh rate <-> lowest
    legion_hz.py 60        # a specific rate in Hz
    legion_hz.py --list    # only print what is available

Needs no root privileges: the switch goes through KDE Plasma's kscreen-doctor.
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(__file__) + "/..")

# pylint: disable=wrong-import-position
from legion_linux import refresh_rate


def main(argv=None):
    parser = argparse.ArgumentParser(description="Change the Lenovo Legion panel refresh rate.")
    parser.add_argument("rate", nargs="?", default="toggle", help="refresh rate in Hz, or 'toggle'")
    parser.add_argument("--list", action="store_true", help="only print the available refresh rates")
    arguments = parser.parse_args(argv)
    try:
        current_panel = refresh_rate.panel()
        if current_panel is None:
            raise refresh_rate.RefreshRateError("No active display was found.")
        if arguments.list:
            current = current_panel.current
            print(f"Current: {current.hz if current else 'unknown'} Hz")
            print("Available: " + " ".join(f"{hz} Hz" for hz in current_panel.rates()))
            return 0
        if arguments.rate == "toggle":
            applied = refresh_rate.toggle()
        else:
            applied = refresh_rate.set_refresh(int(arguments.rate))
    except (refresh_rate.RefreshRateError, ValueError) as error:
        print(f"legion_hz: {error}", file=sys.stderr)
        return 1
    print(f"Refresh rate: {applied} Hz")
    return 0


if __name__ == "__main__":
    sys.exit(main())
