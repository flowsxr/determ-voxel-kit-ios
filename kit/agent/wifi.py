"""Wi-Fi through NetworkManager's nmcli. Passwords travel as argv items, never through a shell, never logged.
Python 3.8, standard library."""
import re
import subprocess
import threading
import time
from typing import List, Optional, Tuple

from .core import WifiError

IFACE = "wlan0"
MAX_NETWORKS = 15
RETRY_SECONDS = 180


class NmWifi:
    def __init__(self, run=subprocess.run, sleep=time.sleep, spawn=None, clock=time.monotonic):
        self._run = run
        self._sleep = sleep
        self._spawn = spawn or (lambda fn: threading.Thread(target=fn, daemon=True).start())
        self._clock = clock
        self._wanted = None                 # the network being tried in the background, if any

    def _nm(self, *args, timeout=10) -> Tuple[int, str]:
        try:
            p = self._run(["nmcli"] + list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          universal_newlines=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return 124, "Error: nmcli did not answer."
        except OSError as e:
            return 127, "Error: %s" % e
        return p.returncode, p.stdout or ""

    def _active(self) -> Tuple[Optional[str], Optional[str]]:
        _, out = self._nm("-t", "-f", "GENERAL.CONNECTION,IP4.ADDRESS", "device", "show", IFACE)
        name = ip = None
        for line in out.splitlines():
            key, _, value = line.partition(":")
            if key == "GENERAL.CONNECTION" and value not in ("", "--"):
                name = value
            elif key.startswith("IP4.ADDRESS") and ip is None and value:
                ip = value.split("/")[0]
        return name, (ip if name else None)

    def status(self) -> Tuple[Optional[str], Optional[str], bool]:
        name, ip = self._active()
        if not ip:
            name = None                     # still joining, or dropped: named by NetworkManager but not on the network
        _, out = self._nm("-t", "-f", "CONNECTIVITY", "general")
        return name, ip, out.strip() == "full"      # internet may also come through the cable

    def _saved(self) -> List[str]:
        _, out = self._nm("-t", "-f", "NAME,TYPE", "connection", "show")
        return [_fields(line)[0] for line in out.splitlines() if line.endswith(":802-11-wireless")]

    def networks(self) -> List[dict]:
        """Networks the kit remembers (no password needed again) and others in range, best first."""
        self._nm("device", "wifi", "rescan", "ifname", IFACE)
        self._sleep(3)
        _, out = self._nm("-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list", "ifname", IFACE)
        seen = {}
        for line in out.splitlines():
            parts = _fields(line)
            if len(parts) < 3 or not parts[0]:
                continue
            ssid, security = parts[0], parts[2]
            signal = int(parts[1]) if parts[1].isdigit() else 0
            kind = "login" if "802.1X" in security else "password" if security.strip("- ") else "open"
            if ssid not in seen or signal > seen[ssid]["signal"]:
                seen[ssid] = {"ssid": ssid, "signal": signal, "kind": kind, "known": False}
        saved = self._saved()
        known = [dict(seen.pop(n), known=True) if n in seen else {"ssid": n, "signal": 0, "kind": "password", "known": True}
                 for n in saved]
        known.sort(key=lambda n: -n["signal"])
        return (known + sorted(seen.values(), key=lambda n: -n["signal"]))[:MAX_NETWORKS]

    def join(self, ssid: str, password: Optional[str] = None) -> bool:
        """With no password: a network the kit remembers, or an open one.

        True when the kit is on the network. False when the network is not letting the kit on yet (out of range, or a
        phone hotspot that only admits new devices while its settings screen is open): the kit then keeps trying by
        itself for RETRY_SECONDS, because the person cannot be on that screen and in this app at once."""
        if ssid.startswith("-"):
            raise WifiError("could not join: that network name is not supported")
        self._wanted = None                                     # any earlier background tries give up
        previous, _ = self._active()
        existed = ssid in self._saved()
        if password is None and existed:
            attempt = ("connection", "up", "id", ssid, "ifname", IFACE)
        elif password is None:
            attempt = ("device", "wifi", "connect", ssid, "ifname", IFACE)
        else:
            attempt = ("device", "wifi", "connect", ssid, "password", password, "ifname", IFACE)
        # The phone waits 35 s for an answer, so the worst case here (try, look again, try once more) stays under that.
        rc, out = self._nm("--wait", "15", *attempt, timeout=18)
        if rc != 0 and _absent(out):
            self._nm("device", "wifi", "rescan", "ifname", IFACE)     # the list of networks is often stale: look again
            self._sleep(4)
            rc, out = self._nm("--wait", "8", *attempt, timeout=10)
        if rc == 0:
            return True
        text = out.strip()
        if _refused(text):
            if not existed:
                self._nm("connection", "delete", "id", ssid)
            self._back_to(previous, ssid)
            raise WifiError("the saved password no longer works: enter it again" if password is None and existed
                            else "this network needs a password" if password is None else "wrong password")
        if _absent(text) or _dropped(text):
            if ssid not in self._saved():
                if password is None:
                    self._back_to(previous, ssid)
                    raise WifiError("network not found. Check the name and that it is in range")
                self._nm("connection", "add", "type", "wifi", "ifname", IFACE, "con-name", ssid, "ssid", ssid,
                         "wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", password)
            self._wanted = ssid
            self._spawn(lambda: self._keep_trying(ssid, previous))
            return False
        if not existed:
            self._nm("connection", "delete", "id", ssid)
        self._back_to(previous, ssid)
        raise WifiError("could not join: %s" % (text.splitlines()[-1] if text else "no answer from the network service"))

    def _back_to(self, previous: Optional[str], ssid: str) -> None:
        """Rejoin the network the kit was on, without holding up the answer to the phone."""
        if previous and previous != ssid:
            self._spawn(lambda: self._nm("connection", "up", "id", previous, timeout=30))

    def _keep_trying(self, ssid: str, previous: Optional[str]) -> None:
        deadline = self._clock() + RETRY_SECONDS
        while self._wanted == ssid and self._clock() < deadline:
            self._nm("device", "wifi", "rescan", "ifname", IFACE)
            self._sleep(4)
            if self._wanted != ssid:
                return
            rc, out = self._nm("--wait", "12", "connection", "up", "id", ssid, "ifname", IFACE, timeout=20)
            if rc == 0:
                self._wanted = None
                return
            if _refused(out):
                break
            self._sleep(8)
        if self._wanted == ssid:
            self._wanted = None
            self._nm("connection", "down", "id", ssid)          # stop NetworkManager hammering the network
            if previous and previous != ssid:
                self._nm("connection", "up", "id", previous, timeout=30)


def _refused(text: str) -> bool:
    return "Secrets were required" in text or ("password" in text.lower() and "invalid" in text.lower())


def _dropped(text: str) -> bool:
    return "IP configuration could not be reserved" in text or "Timeout expired" in text or "did not answer" in text


def _absent(text: str) -> bool:
    return "No network with SSID" in text or "No suitable device" in text or "could not be found" in text


def _fields(line: str) -> List[str]:
    """Split one line of nmcli's terse output, where a colon inside a value is written as backslash colon."""
    return [p.replace("\\:", ":").replace("\\\\", "\\") for p in re.split(r"(?<!\\):", line)]
