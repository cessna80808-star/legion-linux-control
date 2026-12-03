"""Switch the refresh rate of the built-in panel on KDE Plasma.

``kscreen-doctor`` changes the mode through KWin over the session bus, so it
needs no root privileges. ``legion_gui`` runs as root for the embedded
controller interfaces, so when it is root this module drops back to the
desktop user (``SUDO_UID``/``PKEXEC_UID``, or the owner of ``/run/user/*``)
before calling ``kscreen-doctor``. ``legion_hz.py`` uses the same module for
keyboard-shortcut bindings.
"""

import glob
import json
import logging
import os
import pwd
import re
import shutil
import subprocess
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

log = logging.getLogger(__name__)

MODE_NAME_PATTERN = re.compile(r"(\d+)x(\d+)@(\d+)")


class RefreshRateError(RuntimeError):
    """KDE/kscreen-doctor is unavailable or the mode switch failed."""


@dataclass(frozen=True)
class PanelMode:
    mode_id: str
    name: str
    width: int
    height: int
    hz: int


@dataclass
class Panel:
    name: str
    current_mode_id: Optional[str]
    modes: List[PanelMode]

    @property
    def current(self) -> Optional[PanelMode]:
        for mode in self.modes:
            if mode.mode_id == self.current_mode_id:
                return mode
        return None

    def rates(self) -> List[int]:
        """Refresh rates available at the current resolution, ascending."""
        current = self.current
        if current is None:
            return []
        same_size = {
            mode.hz for mode in self.modes if (mode.width, mode.height) == (current.width, current.height)
        }
        return sorted(same_size)


def _desktop_identity() -> Tuple[int, int]:
    """uid/gid of the user whose desktop session owns the display."""
    if os.geteuid() != 0:
        return os.geteuid(), os.getegid()
    for variable in ("PKEXEC_UID", "SUDO_UID"):
        value = os.environ.get(variable, "")
        if value.isdigit() and int(value) != 0:
            user = pwd.getpwuid(int(value))
            return user.pw_uid, user.pw_gid
    for runtime_dir in sorted(glob.glob("/run/user/*")):
        name = os.path.basename(runtime_dir)
        if not name.isdigit() or int(name) == 0:
            continue
        if glob.glob(os.path.join(runtime_dir, "wayland-*")) or os.path.exists(os.path.join(runtime_dir, "bus")):
            user = pwd.getpwuid(int(name))
            return user.pw_uid, user.pw_gid
    return 0, 0


def _session_env(uid: int) -> Dict[str, str]:
    runtime_dir = f"/run/user/{uid}" if uid else os.environ.get("XDG_RUNTIME_DIR", "")
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "XDG_RUNTIME_DIR": runtime_dir,
        "DBUS_SESSION_BUS_ADDRESS": os.environ.get("DBUS_SESSION_BUS_ADDRESS", f"unix:path={runtime_dir}/bus"),
        "DISPLAY": os.environ.get("DISPLAY", ":0"),
    }
    sockets = [
        path for path in sorted(glob.glob(os.path.join(runtime_dir, "wayland-*"))) if not path.endswith(".lock")
    ]
    if sockets:
        env["WAYLAND_DISPLAY"] = os.path.basename(sockets[0])
    return env


def _run(arguments: List[str]) -> "subprocess.CompletedProcess[str]":
    executable = shutil.which("kscreen-doctor")
    if executable is None:
        raise RefreshRateError("kscreen-doctor is not installed (KDE Plasma is required).")
    uid, gid = _desktop_identity()
    options = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "timeout": 15,
        "env": _session_env(uid),
        "check": False,
    }
    try:
        if os.geteuid() == 0 and uid != 0:
            return subprocess.run([executable] + arguments, user=uid, group=gid, extra_groups=[gid], **options)
        return subprocess.run([executable] + arguments, **options)
    except (OSError, subprocess.SubprocessError) as error:
        raise RefreshRateError(f"Could not run kscreen-doctor: {error}") from error


def panels() -> List[Panel]:
    """Enabled outputs and their modes, as KWin reports them."""
    result = _run(["-j"])
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RefreshRateError(detail or "kscreen-doctor failed.")
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RefreshRateError(f"Could not read the display configuration: {error}") from error
    found = []
    for output in data.get("outputs", []):
        if not output.get("enabled") or not output.get("connected"):
            continue
        modes = []
        for mode in output.get("modes", []):
            match = MODE_NAME_PATTERN.match(str(mode.get("name", "")))
            if match is None:
                continue
            modes.append(
                PanelMode(
                    mode_id=str(mode.get("id")),
                    name=str(mode["name"]),
                    width=int(match.group(1)),
                    height=int(match.group(2)),
                    hz=int(match.group(3)),
                )
            )
        if not modes:
            continue
        current_id = output.get("currentModeId")
        found.append(Panel(str(output.get("name", "")), None if current_id is None else str(current_id), modes))
    return found


def panel() -> Optional[Panel]:
    """The first enabled output that reports a current mode."""
    for candidate in panels():
        if candidate.current is not None:
            return candidate
    return None


def panel_rates(target: Panel) -> List[int]:
    return target.rates()


def set_refresh(hz: int) -> int:
    """Switch the current resolution to ``hz`` and return the rate actually set."""
    target_panel = panel()
    if target_panel is None:
        raise RefreshRateError("No active display was found.")
    current = target_panel.current
    if current is None:
        raise RefreshRateError("The current display mode could not be determined.")
    target = None
    for mode in target_panel.modes:
        if mode.hz == hz and (mode.width, mode.height) == (current.width, current.height):
            # Prefer the exact resolution over a similarly named mode.
            target = mode
            break
    if target is None:
        raise RefreshRateError(f"{hz} Hz is not available at {current.width}x{current.height}.")
    messages = []
    for selector in (target.name, target.mode_id):
        result = _run([f"output.{target_panel.name}.mode.{selector}"])
        message = (result.stderr or result.stdout).strip()
        if message:
            messages.append(message)
        updated = panel()
        if updated is not None and updated.current is not None and updated.current.hz == hz:
            log.info("Refresh rate is now %d Hz", hz)
            return hz
    raise RefreshRateError("; ".join(dict.fromkeys(messages)) or f"{hz} Hz could not be activated.")


def toggle() -> int:
    """Switch to the highest refresh rate, or back to the lowest one."""
    target_panel = panel()
    if target_panel is None:
        raise RefreshRateError("No active display was found.")
    rates = target_panel.rates()
    if not rates:
        raise RefreshRateError("The display reports no switchable refresh rates.")
    current = target_panel.current.hz if target_panel.current else rates[0]
    return set_refresh(rates[0] if current >= rates[-1] else rates[-1])
