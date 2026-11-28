"""Live preview: shrink the camera's 4K stills on the kit and serve them over plain HTTP on the local network.
Python 3.8, standard library, plus the gst-launch-1.0 program for the shrinking."""
import json
import os
import shutil
import re
import struct
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Iterator, Optional

BOUNDARY = "determ"
GST = ["gst-launch-1.0", "-q", "fdsrc", "fd=0", "!", "jpegparse", "!", "jpegdec", "!", "videoscale", "!",
       "video/x-raw,width=480,height=270", "!", "jpegenc", "quality=60", "!", "multipartmux", "boundary=" + BOUNDARY,
       "!", "fdsink", "fd=1"]


DEPTH_WH = (160, 144)            # the capture process sends depth already shrunk and coloured, as raw RGB
DEPTH_GST = ["gst-launch-1.0", "-q", "fdsrc", "fd=0", "!", "rawvideoparse", "width=%d" % DEPTH_WH[0],
             "height=%d" % DEPTH_WH[1], "format=rgb", "framerate=5/1", "!", "videoconvert", "!", "videoscale", "!",
             "video/x-raw,width=480,height=432", "!", "jpegenc", "quality=70", "!", "multipartmux",
             "boundary=" + BOUNDARY, "!", "fdsink", "fd=1"]


def parse_multipart(stream) -> Iterator[bytes]:
    """Yield each part's body from a multipart stream whose parts carry Content-Length."""
    while True:
        length = None
        while True:
            line = stream.readline()
            if not line:
                return
            line = line.strip()
            if line.lower().startswith(b"content-length:"):
                length = int(line.split(b":", 1)[1])
            elif not line and length is not None:
                break
        body = stream.read(length)
        if len(body) < length:
            return
        yield body


class Shrinker:
    """Feeds full-size JPEGs through one long-lived GStreamer process and keeps the newest small one."""

    def __init__(self, source: Callable[[], Optional[bytes]], argv=GST, interval: float = 0.2):
        self._source, self._argv, self._interval = source, argv, interval
        self._latest, self._lock = None, threading.Lock()
        threading.Thread(target=self._run, daemon=True).start()

    def latest(self) -> Optional[bytes]:
        with self._lock:
            return self._latest

    def _set(self, value):
        with self._lock:
            self._latest = value

    def _run(self):
        while True:
            try:
                proc = subprocess.Popen(self._argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            except OSError:
                time.sleep(5)
                continue
            threading.Thread(target=self._collect, args=(proc,), daemon=True).start()
            last, idle = None, 0.0
            try:
                while proc.poll() is None:
                    jpg = self._source()
                    if jpg is None:
                        idle += self._interval
                        if idle > 2:
                            self._set(None)                 # camera gone: stop showing a stale picture
                    elif jpg is not last:
                        last, idle = jpg, 0.0
                        proc.stdin.write(jpg)
                        proc.stdin.flush()
                    time.sleep(self._interval)
            except OSError:
                pass
            proc.kill()
            time.sleep(1)

    def _collect(self, proc):
        try:
            for part in parse_multipart(proc.stdout):
                self._set(part)
        except (OSError, ValueError):
            pass


PLAY_RATE = 10            # pictures a second in a replay: the camera keeps a still every third frame of 30


def pause_before_next(sent: int, interval: float, started: float, now: float) -> float:
    """How long to wait before the next picture of a replay so that picture n goes out n intervals after the start,
    whatever reading and sending cost. The phone's seek bar moves by the clock and must not run ahead."""
    return max(0.0, started + sent * interval - now)


def _whole(text, default):
    """A whole number of zero or more from a query string, or `default`."""
    return int(text) if text and text.isdigit() else default


def serve(port: int, latest: Callable[[], Optional[bytes]], host: str = "0.0.0.0", interval: float = 0.2,
          depth: Optional[Callable[[], Optional[bytes]]] = None, rec_root: Optional[str] = None,
          play_argv=None, play_interval: float = 0.1, pair=None, calib=None) -> ThreadingHTTPServer:
    """/preview.jpg|.mjpg and /depth.jpg|.mjpg are live. /rec/<name>/play.mjpg replays a recording's stills, shrunk,
    at the speed they were taken (about 10 a second). For the 3D view: /calib.json, and /pair.bin = "DPC1",
    width and height (uint16), JPEG length (uint32), depth as uint16 millimetres, then the matching colour JPEG."""
    play_argv = play_argv or GST
    streams = {"preview": latest, "depth": depth or (lambda: None)}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, *a):
            pass

        def do_GET(self):
            path = self.path.split("?")[0]
            built = re.fullmatch(r"/rec/(rec_\d{8}_\d{6})/(mesh\.bin|mesh\.json|model\.glb)", path)
            if built:                       # the 3D model built on the kit (plain and photo-textured), and the facts about it
                name, kind = {"mesh.bin": ("mesh.bin", "application/octet-stream"), "mesh.json": ("info.json", "application/json"),
                              "model.glb": ("model.glb", "model/gltf-binary")}[built.group(2)]
                self._file(os.path.join(rec_root or "", built.group(1), "mesh", name), kind)
                return
            played = re.fullmatch(r"/rec/(rec_\d{8}_\d{6})/(play\.mjpg|info\.json)", path)
            if played and played.group(2) == "info.json":
                stills = self._stills(played.group(1))
                self._bytes(None if stills is None else json.dumps({"stills": len(stills[1]), "rate": PLAY_RATE}).encode(),
                            "application/json")
                return
            if played:
                query = dict(q.split("=", 1) for q in self.path.partition("?")[2].split("&") if "=" in q)
                self._play(played.group(1), _whole(query.get("from"), 0), _whole(query.get("count"), None))
                return
            if path == "/pair.bin":
                p = pair() if pair else None
                self._bytes(b"DPC1" + struct.pack("<HHI", p[0], p[1], len(p[3])) + p[2] + p[3] if p else None,
                            "application/octet-stream")
                return
            if path == "/calib.json":
                c = calib() if calib else None
                self._bytes(json.dumps(c).encode() if c else None, "application/json")
                return
            name, _, kind = path.lstrip("/").partition(".")
            latest = streams.get(name)
            if latest is None:
                self.send_error(404)
            elif kind == "jpg":
                jpg = latest()
                if jpg is None:
                    self.send_error(503, "no picture yet")
                    return
                self.send_response(200)
                self._common("image/jpeg")
                self.send_header("Content-Length", str(len(jpg)))
                self.end_headers()
                self.wfile.write(jpg)
            elif kind == "mjpg":
                self.send_response(200)
                self._common("multipart/x-mixed-replace; boundary=" + BOUNDARY)
                self.end_headers()
                sent = None
                try:
                    while True:
                        jpg = latest()
                        if jpg is not None and jpg is not sent:
                            sent = jpg
                            self.wfile.write(("--%s\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n"
                                              % (BOUNDARY, len(jpg))).encode() + jpg + b"\r\n")
                            self.wfile.flush()
                        time.sleep(interval)
                except OSError:
                    pass
            else:
                self.send_error(404)

        def _stills(self, name):
            folder = os.path.join(rec_root, name, "color") if rec_root else None
            if not folder or not os.path.isdir(folder):
                return None
            return folder, sorted(f for f in os.listdir(folder) if f.endswith(".jpg"))

        def _play(self, name, start=0, count=None):
            """Replay from picture `start`, `count` pictures or to the end: what the phone's seek bar asks for."""
            found = self._stills(name)
            if found is None:
                self.send_error(404)
                return
            folder, stills = found
            stills = stills[start:] if count is None else stills[start:start + count]
            self.send_response(200)
            self._common("multipart/x-mixed-replace; boundary=" + BOUNDARY)
            self.end_headers()
            try:
                proc = subprocess.Popen(play_argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            except OSError:
                return

            def feed():
                try:
                    started = time.monotonic()
                    for n, f in enumerate(stills):
                        with open(os.path.join(folder, f), "rb") as fh:
                            proc.stdin.write(fh.read())
                        proc.stdin.flush()
                        time.sleep(pause_before_next(n + 1, play_interval, started, time.monotonic()))
                except (OSError, ValueError):
                    pass                                    # the viewer left, or the recording was deleted mid-play
                finally:
                    try:
                        proc.stdin.close()                  # always: an open pipe would keep the shrinker alive for good
                    except (OSError, ValueError):
                        pass
            threading.Thread(target=feed, daemon=True).start()
            try:
                while True:
                    chunk = proc.stdout.read1(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except OSError:
                pass
            finally:
                proc.kill()
                proc.wait()

        def _file(self, path, content_type):
            try:
                f = open(path, "rb")
            except OSError:
                self.send_error(404)
                return
            with f:
                self.send_response(200)
                self._common(content_type)
                self.send_header("Content-Length", str(os.fstat(f.fileno()).st_size))
                self.end_headers()
                try:
                    shutil.copyfileobj(f, self.wfile, 1 << 16)
                except OSError:
                    pass                    # the phone went away mid-download

        def _bytes(self, body, content_type):
            if body is None:
                self.send_error(503, "not ready yet")
                return
            self.send_response(200)
            self._common(content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _common(self, content_type):
            self.send_header("Content-Type", content_type)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-store")

    ThreadingHTTPServer.daemon_threads = True
    return ThreadingHTTPServer((host, port), Handler)
