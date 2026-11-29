"""Getting the kit's Bluetooth adapter back when BlueZ loses it.

The kit's Realtek combo chip (RTL8852CE, Bluetooth over USB with the vendor's rtk_btusb driver) sometimes drops out:
the kernel still lists hci0, but down, with address 00:00:00:00:00:00, and bluetoothd reports no controllers. Without
an adapter the kit cannot advertise, so the app finds nothing. Reloading the driver and restarting bluetoothd brings it
back (seen 2026-11-29 after 7 hours like this). Python 3.8, standard library."""
import os
import subprocess
import time
from typing import Callable, List, Optional

KNOWN_MODULES = ("rtk_btusb", "btusb")
MISSING_FOR_S = 30           # give bluetoothd and the chip this long to come back on their own
BETWEEN_TRIES_S = 120        # then reload the driver at most this often


class AdapterWatch:
    """Decides when a missing adapter has been missing long enough to reset the driver."""

    def __init__(self, clock: Callable[[], float] = time.monotonic, missing_for: float = MISSING_FOR_S,
                 between: float = BETWEEN_TRIES_S):
        self._clock, self._missing_for, self._between = clock, missing_for, between
        self._missing_since: Optional[float] = None
        self._last_try: Optional[float] = None

    def seen(self, present: bool) -> bool:
        """Report whether the adapter is there now. True means: reset the driver now."""
        now = self._clock()
        if present:
            self._missing_since = None
            return False
        if self._missing_since is None:
            self._missing_since = now
        if now - self._missing_since < self._missing_for:
            return False
        if self._last_try is not None and now - self._last_try < self._between:
            return False
        self._last_try = now
        return True


def driver_module(sys_root: str = "/sys") -> Optional[str]:
    """The kernel module behind hci0, or the first known Bluetooth USB module that is loaded."""
    link = os.path.join(sys_root, "class/bluetooth/hci0/device/driver/module")
    if os.path.exists(link):
        return os.path.basename(os.path.realpath(link))
    for name in KNOWN_MODULES:
        if os.path.isdir(os.path.join(sys_root, "module", name)):
            return name
    return None


def installed_module(run=subprocess.run) -> Optional[str]:
    """The first known Bluetooth USB driver this kernel has, for when none is loaded to tell us."""
    for name in KNOWN_MODULES:
        try:
            if run(["modinfo", "-n", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10).returncode == 0:
                return name
        except (OSError, subprocess.TimeoutExpired):
            pass
    return None


def reset_steps(module: Optional[str], loaded: bool) -> List[List[str]]:
    steps = ([["modprobe", "-r", module]] if loaded else []) + [["modprobe", module]] if module else []
    return steps + [["hciconfig", "hci0", "up"], ["systemctl", "restart", "bluetooth"]]


def reset(log: Callable[..., None], module: Optional[str] = None, run=subprocess.run, sleep=time.sleep,
          sys_root: str = "/sys") -> None:
    """Reload the Bluetooth driver and restart bluetoothd. Takes about 10 s; call it off the GLib thread.
    module: the driver seen while the adapter worked, used when nothing is loaded now."""
    loaded = driver_module(sys_root)
    module = loaded or module or installed_module(run)
    log("Bluetooth adapter missing, reloading driver %s and restarting bluetoothd" % (module or "(none found)"))
    for argv in reset_steps(module, loaded is not None):
        try:
            p = run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=30)
            if p.returncode != 0:
                log(" ".join(argv), "failed:", (p.stdout or "").strip()[:200])
        except (OSError, subprocess.TimeoutExpired) as e:
            log(" ".join(argv), "failed:", e)
        sleep(3 if argv[0] == "modprobe" else 1)
