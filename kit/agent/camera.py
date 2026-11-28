"""Starts and stops the capture process on the kit and talks to it.

The Orbbec SDK exists only inside the vendor's container image, and only one program can open the camera.
So taking the camera means: stop whoever has it (the Mac tool's streamer, the vendor's Flowbit client),
run dv_capture.py in a container from that image, and connect to it. Releasing puts Flowbit back.
Python 3.8, standard library."""
import collections
import json
import os
import socket
import struct
import subprocess
import threading
import time
from typing import Iterator, Optional, Tuple

from .core import CameraError

IMAGE = "determtech/determ_flowbit_client:1.5.0"
FLOWBIT, MAC_STREAM, CAPTURE = "determ_flowbit_client", "dv_stream", "determ_capture"
VENDOR_DIR = "/home/determtech/determ_flowbit_client_1.5.0"
PORT = 8771
IMU = struct.Struct("<BQfff")


class DockerCamera:
    def __init__(self, rec_root: str, run=subprocess.run, connect=socket.create_connection, sleep=time.sleep,
                 start_timeout: float = 25.0, capture_dir: Optional[str] = None, background: bool = False):
        self.rec_root, self._run, self._connect, self._sleep = rec_root, run, connect, sleep
        self._start_timeout = start_timeout
        self._capture_dir = capture_dir or os.path.join(os.path.dirname(os.path.abspath(__file__)), "capture")
        self._sock = None
        self._background = background        # True: acquire() returns at once and the camera comes up on a thread
        self.starting = False
        self._failed = None                  # why the last background start failed, until acquire() reports it
        self._wanted = False
        self._restore_flowbit = False
        self._lock = threading.Lock()
        self._jpeg = None
        self._depth = None                   # latest depth picture: 160x144 RGB, already coloured
        self._depth_raw = None               # (width, height, uint16 millimetres) for the 3D view
        self._calib = None
        self._progress = None
        self._imu = collections.deque(maxlen=4000)
        self.last_error = None               # last E record from the capture process

    # ---- core.Camera -------------------------------------------------------------------------------------
    @property
    def ready(self) -> bool:
        return self._sock is not None

    def acquire(self) -> None:
        """Take the camera. In background mode this returns at once; a failed start is raised by the next call."""
        self._wanted = True
        if self.ready or self.starting:
            return
        if not self._background:
            self._bring_up()
            return
        if self._failed:
            reason, self._failed = self._failed, None
            raise CameraError(reason)
        self.starting = True
        threading.Thread(target=self._bring_up_quietly, daemon=True).start()

    def _bring_up_quietly(self):
        try:
            self._bring_up()
        except CameraError as e:
            self._failed = str(e)
        finally:
            self.starting = False
        if not self._wanted and self.ready:      # released while it was still starting
            self.release()

    def _bring_up(self) -> None:
        running = set(self._docker("ps", "--format", "{{.Names}}").split())
        self._restore_flowbit = bool(running & {FLOWBIT, MAC_STREAM})
        if MAC_STREAM in running:                       # its wrapper script starts Flowbit as soon as it dies
            self._docker("kill", MAC_STREAM)
            self._sleep(2)
        self._docker("rm", "-f", CAPTURE)
        if FLOWBIT in set(self._docker("ps", "--format", "{{.Names}}").split()):
            self._docker("stop", "-t", "5", FLOWBIT)
            self._sleep(2)                              # give the USB camera a moment to be let go
        inner = ("mkdir -p extensions && ln -sfn ../depthengine extensions/depthengine; "
                 "exec python3 -u /opt/determ-capture/dv_capture.py '%s' %d" % (self.rec_root, PORT))
        self._docker("run", "-d", "--name", CAPTURE, "--runtime", "nvidia", "--privileged", "--network", "host",
                     "-v", "/usr/local/cuda:/usr/local/cuda", "-v", "%s:%s" % (self.rec_root, self.rec_root),
                     "-v", "%s:/opt/determ-capture:ro" % self._capture_dir, "-u", "root", "--entrypoint", "sh",
                     "-w", VENDOR_DIR, "-e", "LD_LIBRARY_PATH=%s:/usr/local/cuda/lib64" % VENDOR_DIR,
                     "-e", "NVIDIA_VISIBLE_DEVICES=all", "-e", "NVIDIA_DRIVER_CAPABILITIES=all", IMAGE, "-c", inner)
        end = time.time() + self._start_timeout
        sock = None
        while sock is None and time.time() < end:
            try:
                sock = self._connect(("127.0.0.1", PORT), timeout=3)
            except OSError:
                self._sleep(0.5)
                time.sleep(0.01)
        if sock is None:
            reason = self._why_not_started()
            self._docker("rm", "-f", CAPTURE)
            self._put_back()
            raise CameraError(reason)
        sock.settimeout(None)
        self._sock = sock
        threading.Thread(target=self._read, args=(sock,), daemon=True).start()

    def release(self) -> None:
        self._wanted = False
        self.last_error = None
        if self.starting:                    # the start-up thread finishes, sees it is no longer wanted, and releases
            return
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.sendall(b"quit\n")
                sock.close()
            except OSError:
                pass
        self._docker("rm", "-f", CAPTURE)
        self._clear()
        self._put_back()

    def start(self, name: str) -> None:
        self.last_error = None
        self._send("start %s\n" % name)

    def stop(self) -> None:
        self._send("stop\n")
        with self._lock:
            self._progress = None

    def set_exposure(self, ms: Optional[float]) -> None:
        self.last_error = None
        self._send("exposure %s\n" % ("auto" if ms is None else ("%g" % ms)))

    def progress(self) -> Optional[Tuple[int, int]]:
        with self._lock:
            return self._progress

    # ---- for the preview and the tilt indicator ------------------------------------------------------------
    def latest_jpeg(self) -> Optional[bytes]:
        with self._lock:
            return self._jpeg

    def latest_depth(self) -> Optional[bytes]:
        with self._lock:
            return self._depth

    def latest_depth_raw(self) -> Optional[Tuple[int, int, bytes]]:
        with self._lock:
            return self._depth_raw

    def calibration(self) -> Optional[dict]:
        with self._lock:
            return self._calib

    def imu_samples(self) -> Iterator[Tuple[int, int, float, float, float]]:
        while True:
            try:
                yield self._imu.popleft()
            except IndexError:
                return

    # ---- internals ---------------------------------------------------------------------------------------
    def _docker(self, *args) -> str:
        try:
            p = self._run(["docker"] + list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          universal_newlines=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as e:
            return "docker: %s" % e
        return p.stdout or ""

    def _put_back(self):
        if self._restore_flowbit:
            self._docker("start", FLOWBIT)

    def _why_not_started(self) -> str:
        lines = [l.strip() for l in self._docker("logs", "--tail", "20", CAPTURE).splitlines() if l.strip()]
        last = lines[-1] if lines else "no output"
        text = " ".join(lines).lower()
        if "no camera found" in text:
            return "camera not found (is the USB cable seated?)"
        if "busy" in text or "in use" in text or "uvc_open failed" in text:   # libuvc -6 is "busy"
            return "camera busy"
        return "capture did not start: %s" % last

    def _send(self, line: str):
        sock = self._sock
        if sock is None:
            raise CameraError("the camera is not ready")
        try:
            sock.sendall(line.encode())
        except OSError:
            self._lost(sock)
            raise CameraError("lost contact with the camera")

    def _clear(self):
        with self._lock:
            self._jpeg = self._depth = self._depth_raw = self._calib = self._progress = None
        self._imu.clear()

    def _lost(self, sock):
        if self._sock is sock:
            self._sock = None
            self._clear()

    def _read(self, sock):
        def exactly(n):
            buf = b""
            while len(buf) < n:
                part = sock.recv(min(1 << 20, n - len(buf)))
                if not part:
                    raise OSError("closed")
                buf += part
            return buf
        try:
            while True:
                head = exactly(5)
                body = exactly(struct.unpack("<I", head[1:])[0])
                kind = head[:1]
                if kind == b"J":
                    with self._lock:
                        self._jpeg = body
                elif kind == b"D":
                    with self._lock:
                        self._depth = body
                elif kind == b"Z":
                    w, h = struct.unpack("<HH", body[:4])
                    with self._lock:
                        self._depth_raw = (w, h, body[4:])
                elif kind == b"H":
                    calib = json.loads(body.decode())
                    with self._lock:
                        self._calib = calib
                elif kind == b"M":
                    self._imu.extend(IMU.iter_unpack(body[:len(body) // IMU.size * IMU.size]))
                elif kind == b"P":
                    p = json.loads(body.decode())
                    with self._lock:
                        self._progress = (int(p["frames"]), int(p["bytes"])) if p.get("rec") else None
                elif kind == b"E":
                    self.last_error = body.decode(errors="replace")
        except (OSError, ValueError, KeyError):
            pass
        self._lost(sock)
