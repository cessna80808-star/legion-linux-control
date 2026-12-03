#!/usr/bin/python3
"""Run one program on the discrete NVIDIA GPU while the screen stays on the iGPU.

    legion_dgpu.py <program> [arguments...]
    legion_dgpu.py --auto <program> [arguments...]
    legion_dgpu.py glxinfo -B        # print which GPU it ended up on

Use it as a launcher wrapper (PrismLauncher, Steam launch options) so games
render on the discrete GPU.

With --auto the decision follows the power mode: in Performance (or Extreme)
the program is sent to the discrete GPU, in every other mode it runs on the
iGPU exactly as it would without the wrapper. That is the mode to use as a
default for all games, because it costs nothing on battery.

This laptop cannot move its panel onto the discrete GPU: its firmware has no
MUX switch (it exposes only the iGPU power mode) and the screen switches with
NVIDIA Advanced Optimus, which only the Windows driver drives. So "dGPU only"
for an application means rendering it on the dGPU with PRIME offload, which
works for OpenGL and Vulkan programs.

Both drivers are handled: the proprietary one offloads through
__NV_PRIME_RENDER_OFFLOAD, nouveau and NVK through DRI_PRIME=1.

The dGPU has to be powered for that: Hybrid, or Auto while on AC power, in the
Graphics switch of legion_gui.
"""

import os
import subprocess
import sys

DISCRETE_PCI_DEVICE = "/sys/bus/pci/devices/0000:01:00.0"
# Only the proprietary driver creates this, so its presence picks the offload style.
NVIDIA_DRIVER = "/proc/driver/nvidia/version"
# The profile legion_gui's Power button and Fn+Q write.
POWER_PROFILE = "/sys/firmware/acpi/platform_profile"
PERFORMANCE_PROFILES = ("performance", "max-power")


def read_power_profile(path=None):
    """The current platform profile, or an empty string when it cannot be read."""
    try:
        with open(POWER_PROFILE if path is None else path, encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def performance_mode(profile=None):
    """Whether the laptop is in Performance or Extreme power mode."""
    current = read_power_profile() if profile is None else profile
    return current in PERFORMANCE_PROFILES


def dgpu_environment(base=None):
    """Environment that sends OpenGL and Vulkan to the discrete GPU."""
    environment = dict(os.environ if base is None else base)
    if os.path.exists(NVIDIA_DRIVER):
        environment["__NV_PRIME_RENDER_OFFLOAD"] = "1"
        environment["__VK_LAYER_NV_optimus"] = "NVIDIA_only"
        environment["__GLX_VENDOR_LIBRARY_NAME"] = "nvidia"
    else:
        environment["DRI_PRIME"] = "1"
    return environment


def run(arguments, environment):
    try:
        return subprocess.call(arguments, env=environment)
    except FileNotFoundError:
        print(f"legion_dgpu: {arguments[0]}: command not found", file=sys.stderr)
        return 127


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    follow_power_mode = bool(arguments) and arguments[0] == "--auto"
    if follow_power_mode:
        arguments.pop(0)
    if not arguments or arguments[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0 if arguments else 2
    if follow_power_mode and not performance_mode():
        # Not in Performance mode: leave the program on the iGPU, untouched.
        return run(arguments, os.environ)
    if not os.path.exists(DISCRETE_PCI_DEVICE):
        print(
            "legion_dgpu: the discrete GPU is switched off. Choose Hybrid (or Auto on AC) in the Graphics "
            "switch of legion_gui, then try again.",
            file=sys.stderr,
        )
        return 1
    return run(arguments, dgpu_environment())


if __name__ == "__main__":
    sys.exit(main())
