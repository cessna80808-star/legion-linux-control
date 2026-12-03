"""Where the built-in screen is wired, and whether the dGPU is powered.

The graphics mode of a Legion laptop is firmware territory, so this reads what
the machine itself reports rather than a stored setting: which DRM card has the
internal panel connector connected, and whether the discrete GPU is on the PCI
bus at all (the embedded controller removes it when it switches the dGPU off).
Both are world readable and need no privileges.
"""

import glob
import os

VENDOR_NAMES = {"0x8086": "Intel GPU", "0x1002": "AMD GPU", "0x10de": "NVIDIA GPU"}
# The connectors the built-in panel hangs off (DP-1 on Intel cards is external).
PANEL_CONNECTORS = ("eDP", "LVDS", "DSI")
# Only the NVIDIA card is treated as the discrete one: an AMD iGPU and an AMD
# dGPU share a vendor id, and no Legion ships that combination with this switch.
DISCRETE_VENDOR = "0x10de"


def _read(path):
    try:
        with open(path, encoding="utf-8") as file:
            return file.read().strip()
    except OSError:
        return None


def _cards():
    """The DRM card nodes (/sys/class/drm/card0, ...) without their connectors."""
    paths = glob.glob("/sys/class/drm/card[0-9]*")
    return [path for path in sorted(paths) if "-" not in os.path.basename(path)]


def panel_gpu():
    """Name and connector of the GPU driving the built-in panel, or None."""
    for card in _cards():
        vendor = _read(os.path.join(card, "device/vendor"))
        for status_path in sorted(glob.glob(card + "-*/status")):
            connector = os.path.basename(os.path.dirname(status_path))
            parts = connector.split("-")
            if len(parts) < 2 or not parts[1].startswith(PANEL_CONNECTORS):
                continue
            if _read(status_path) != "connected":
                continue
            return {"name": VENDOR_NAMES.get(vendor, "GPU"), "connector": connector}
    return None


def discrete_gpu():
    """The discrete GPU while the EC has it powered, or None when it is switched off."""
    for device in sorted(glob.glob("/sys/bus/pci/devices/*")):
        vendor = _read(os.path.join(device, "vendor"))
        device_class = _read(os.path.join(device, "class"))
        if vendor != DISCRETE_VENDOR or not (device_class or "").startswith(("0x0300", "0x0302")):
            continue
        return {"pci": os.path.basename(device), "name": VENDOR_NAMES[DISCRETE_VENDOR]}
    return None
