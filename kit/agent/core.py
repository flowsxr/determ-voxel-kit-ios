"""The kit agent's decisions: who holds the camera, when a recording starts and stops, what each command does.

No hardware here. The camera and Wi-Fi are passed in, so every rule can be tested on a laptop.
Python 3.8, standard library."""
import json
import os
import re
import shutil
import socket
import time
from typing import Callable, Optional, Tuple

from .protocol import ProtocolError, parse_command, reply_error, reply_ok

MAX_SECONDS = 300          # a recording stops by itself at five minutes
MIN_START_MB = 2000        # free space needed to start a recording
STOP_MB = 500              # a running recording is stopped below this
VERSION = "0.1.0"
PREVIEW_PORT = 8770
CAMERA_RETRY_S = 5
START_GRACE_S = 5          # how long the camera has to report that a recording really started
EXPOSURES_MS = ("10", "5", "2.5")      # fixed shutter times offered, besides "auto"
REC_NAME = re.compile(r"rec_\d{8}_\d{6}")


from .mesher import MeshError


class CameraError(Exception):
    pass


class WifiError(Exception):
    pass


class Camera:
    """What the core needs from the camera. See DockerCamera."""
    ready = False
    def acquire(self) -> None: raise NotImplementedError          # raises CameraError(reason)
    def release(self) -> None: raise NotImplementedError
    def start(self, name: str) -> None: raise NotImplementedError
    def stop(self) -> None: raise NotImplementedError
    def progress(self) -> Optional[Tuple[int, int]]: raise NotImplementedError    # frames, bytes
    def set_exposure(self, ms: Optional[float]) -> None: raise NotImplementedError   # None = automatic


class Wifi:
    """What the core needs from Wi-Fi. See NmWifi."""
    def join(self, ssid: str, password: str) -> None: raise NotImplementedError   # raises WifiError(reason)
    def status(self) -> Tuple[Optional[str], Optional[str], bool]: raise NotImplementedError   # ssid, ip, online


def _free_mb(path: str) -> int:
    return shutil.disk_usage(path).free // 1_000_000


class Core:
    def __init__(self, camera, wifi, rec_root: str, clock: Callable[[], float] = time.time,
                 disk_free_mb: Optional[Callable[[], int]] = None, mesher=None):
        self.camera, self.wifi, self.rec_root, self.clock = camera, wifi, rec_root, clock
        self.mesher = mesher             # builds 3D models from recordings; None on a kit without that software
        self.disk_free_mb = disk_free_mb or (lambda: _free_mb(rec_root))
        self.peers = set()
        self.rec = None                  # {"name", "t0", "owner"} while recording
        self.camera_error = None
        self.last_error = None           # why the last recording ended early, until the next one starts
        self._camera_tried = 0.0
        self.exposure = "auto"

    # ---- phones coming and going -------------------------------------------------------------------------
    def on_connect(self, peer: str) -> None:
        self.peers.add(peer)
        self._want_camera()

    def on_disconnect(self, peer: str) -> None:
        self.peers.discard(peer)
        self._maybe_release()

    def tick(self) -> None:
        """Call about once a second."""
        if self.rec:
            age = self.clock() - self.rec["t0"]
            if not self.camera.ready or (age >= START_GRACE_S and self.camera.progress() is None):
                # The capture process died, or never started this recording. Say so now: otherwise the phone
                # shows a running timer for minutes while nothing is being saved.
                self._stop()
                self.last_error = "Recording stopped: the camera stopped working. What was saved is kept."
            elif age >= MAX_SECONDS:
                self._stop()
            elif self.disk_free_mb() < STOP_MB:
                self._stop()
                self.last_error = "Recording stopped: the kit's disk is full."
        elif self.peers and not self.camera.ready and self.clock() - self._camera_tried >= CAMERA_RETRY_S:
            self._want_camera()
        if self.camera.ready:
            self.camera_error = None
        self._maybe_release()

    # ---- commands ----------------------------------------------------------------------------------------
    def handle(self, peer: str, encrypted: bool, raw: bytes) -> bytes:
        try:
            c = parse_command(raw)
        except ProtocolError as e:
            return reply_error(0, str(e))
        try:
            result = getattr(self, "_cmd_" + c.cmd)(peer, encrypted, c.args)
        except (_Refused, CameraError, WifiError) as e:
            return reply_error(c.id, str(e))
        except Exception as e:                                   # never let one bad command take the agent down
            return reply_error(c.id, "the kit hit an error: %s" % e)
        return reply_ok(c.id, **(result or {}))

    def _cmd_identify(self, peer, encrypted, args):
        return {"name": "Determ-" + socket.gethostname()[-6:], "version": VERSION}

    def _cmd_wifi_scan(self, peer, encrypted, args):
        if not encrypted:
            raise _Refused("pair with the kit first")
        return {"networks": self.wifi.networks()}

    def _cmd_wifi_join(self, peer, encrypted, args):
        if not encrypted:
            raise _Refused("pair with the kit first")
        ssid, password = args.get("ssid"), args.get("password")       # no password: a remembered or open network
        if not isinstance(ssid, str) or not ssid or (password is not None and (not isinstance(password, str) or not password)):
            raise _Refused("give the network name and its password")
        return {"joined": bool(self.wifi.join(ssid, password))}     # False: not on yet, the kit keeps trying by itself

    def _cmd_exposure(self, peer, encrypted, args):
        mode = args.get("mode")
        if mode != "auto" and mode not in EXPOSURES_MS:
            raise _Refused("exposure can be auto, 10, 5 or 2.5 ms")
        if not self.camera.ready:
            raise _Refused("the camera is not ready")
        self.camera.set_exposure(None if mode == "auto" else float(mode))
        self.exposure = mode

    def _cmd_record_start(self, peer, encrypted, args):
        if self.rec:
            raise _Refused("already recording")
        if not self.camera.ready:
            self._want_camera()
            if not self.camera.ready:
                raise _Refused(self.camera_error or "the camera is starting, try again in a few seconds")
        if self.disk_free_mb() < MIN_START_MB:
            raise _Refused("not enough space on the kit: delete some recordings first")
        if self.mesher and self.mesher.state():
            self.mesher.cancel()             # recording wins: a build can be run again, this moment cannot
        name = time.strftime("rec_%Y%m%d_%H%M%S", time.localtime(self.clock()))
        self.camera.start(name)
        self.rec = {"name": name, "t0": self.clock(), "owner": peer}
        self.last_error = None

    def _cmd_record_stop(self, peer, encrypted, args):
        if not self.rec:
            raise _Refused("not recording")
        if self.rec["owner"] != peer:
            raise _Refused("another phone started this recording")
        self._stop()

    def _cmd_recordings(self, peer, encrypted, args):
        active = self.rec["name"] if self.rec else None
        names = sorted((n for n in os.listdir(self.rec_root) if REC_NAME.fullmatch(n) and n != active), reverse=True)
        return {"recordings": [self._describe(n) for n in names]}

    def _cmd_delete(self, peer, encrypted, args):
        name = args.get("name")
        if not isinstance(name, str) or not REC_NAME.fullmatch(name):
            raise _Refused("no such recording")
        if self.rec and self.rec["name"] == name:
            if self.rec["owner"] != peer:
                raise _Refused("another phone started this recording")
            raise _Refused("still recording: stop it first")
        path = os.path.join(self.rec_root, name)
        if not os.path.isdir(path):
            raise _Refused("no such recording")
        if self.mesher and (self.mesher.state() or {}).get("name") == name:
            self.mesher.cancel()
        shutil.rmtree(path)

    def _cmd_mesh_build(self, peer, encrypted, args):
        name = args.get("name")
        if not isinstance(name, str) or not REC_NAME.fullmatch(name) or not os.path.isdir(os.path.join(self.rec_root, name)):
            raise _Refused("no such recording")
        if self.rec:
            raise _Refused("stop recording first")
        if not self.mesher:
            raise _Refused("3D models are not set up on this kit")
        try:
            self.mesher.start(name)
        except MeshError as e:
            raise _Refused(str(e))

    def _cmd_mesh_cancel(self, peer, encrypted, args):
        if self.mesher:
            self.mesher.cancel()

    # ---- status ------------------------------------------------------------------------------------------
    def status(self) -> dict:
        ssid, ip, online = self.wifi.status()
        rec = None
        if self.rec:
            frames, nbytes = self.camera.progress() or (0, 0)
            rec = {"name": self.rec["name"], "seconds": int(self.clock() - self.rec["t0"]), "frames": frames,
                   "mb": round(nbytes / 1e6)}
        camera_down = bool(self.peers) and not self.camera.ready and self.camera_error
        return {"state": "recording" if rec else "error" if camera_down else "idle",
                "camera": bool(self.camera.ready), "disk_free_mb": int(self.disk_free_mb()),
                "wifi_ssid": ssid, "ip": ip, "online": bool(online), "rec": rec,
                "error": (self.camera_error if camera_down else None) or self.last_error,
                "version": VERSION, "preview_port": PREVIEW_PORT, "exposure": self.exposure,
                "mesh": self.mesher.state() if self.mesher else None,
                "mesh_error": self.mesher.error if self.mesher else None}

    # ---- internals ---------------------------------------------------------------------------------------
    def _want_camera(self):
        if self.camera.ready:
            return
        self._camera_tried = self.clock()
        try:
            self.camera.acquire()             # may return before the camera is up (it starts in the background)
        except CameraError as e:
            self.camera_error = str(e)
        if self.camera.ready:
            self.camera_error = None

    def _maybe_release(self):
        if not self.peers and not self.rec and self.camera.ready:
            self.camera.release()
            self.exposure = "auto"            # the camera starts on automatic exposure every time

    def _stop(self):
        rec, self.rec = self.rec, None
        frames, _ = self.camera.progress() or (0, 0)
        try:
            self.camera.stop()
        except CameraError:
            pass                              # it has already gone; what it wrote is still worth listing
        path = os.path.join(self.rec_root, rec["name"])
        if os.path.isdir(path):
            with open(os.path.join(path, "meta.json"), "w") as f:
                json.dump({"seconds": int(self.clock() - rec["t0"]), "frames": frames}, f)
        self._maybe_release()

    def _describe(self, name):
        path = os.path.join(self.rec_root, name)
        seconds = 0
        try:
            with open(os.path.join(path, "meta.json")) as f:
                seconds = int(json.load(f)["seconds"])
        except (OSError, ValueError, KeyError, TypeError):       # no meta (power cut mid-recording): count frames
            try:
                with open(os.path.join(path, "frames.csv")) as f:
                    seconds = max(0, sum(1 for _ in f) - 1) // 30
            except OSError:
                pass
        size = sum(os.path.getsize(os.path.join(d, f)) for d, _, files in os.walk(path) for f in files)
        return {"name": name, "seconds": seconds, "mb": round(size / 1e6), "mesh": bool(self.mesher and self.mesher.has(name))}


class _Refused(Exception):
    pass
