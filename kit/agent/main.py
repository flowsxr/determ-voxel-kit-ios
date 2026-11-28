"""The kit agent: Bluetooth service + camera + recorder + preview, wired together. Run as root on the kit:

    cd /opt/determ-agent && python3 -u -m kit.agent.main

The Bluetooth side runs on the GLib main loop and must never wait. Everything slow (starting the camera,
joining Wi-Fi, deleting recordings) runs on one worker thread, in order."""
import json
import os
import queue
import socket
import sys
import threading
import time

from gi.repository import GLib

from .ble import Peripheral
from .camera import DockerCamera
from .core import Core, PREVIEW_PORT
from .mahony import Mahony
from .preview import DEPTH_GST, Shrinker, serve
from .protocol import pack_motion
from .mesher import Mesher
from .wifi import NmWifi

REC_ROOT = os.environ.get("DETERM_REC_ROOT", "/home/determtech/determ_scan/recordings")


def log(*a):
    print(time.strftime("%H:%M:%S"), "agent:", *a, file=sys.stderr, flush=True)


def main():
    os.makedirs(REC_ROOT, exist_ok=True)
    camera, wifi = DockerCamera(REC_ROOT, background=True), NmWifi()
    core = Core(camera, wifi, REC_ROOT, mesher=Mesher(REC_ROOT))
    shrinker = Shrinker(camera.latest_jpeg)
    depth = Shrinker(camera.latest_depth, argv=DEPTH_GST)

    def pair():
        """Depth and the small colour picture that goes with it, for the phone's 3D view."""
        raw, jpg = camera.latest_depth_raw(), shrinker.latest()
        return (raw[0], raw[1], raw[2], jpg) if raw and jpg else None
    threading.Thread(target=serve(PREVIEW_PORT, shrinker.latest, depth=depth.latest, rec_root=REC_ROOT, pair=pair,
                                  calib=camera.calibration).serve_forever, daemon=True).start()

    work = queue.Queue()
    sent = {"payload": None, "at": 0.0}

    def on_glib(fn, *args):
        GLib.idle_add(lambda: fn(*args) and False)

    def push_status(force=False):
        s = core.status()
        if camera.last_error and not s["error"]:
            s["error"] = camera.last_error
        if s["error"]:
            s["error"] = s["error"][:160]
        payload = json.dumps(s, separators=(",", ":")).encode()
        if force or payload != sent["payload"] or time.time() - sent["at"] >= 2:
            sent["payload"], sent["at"] = payload, time.time()
            on_glib(peripheral.set_status, payload)

    def connected(peer):
        push_status(force=True)
        core.on_connect(peer)
        push_status(force=True)

    def disconnected(peer):
        core.on_disconnect(peer)
        push_status()

    def command(peer, raw):
        reply = core.handle(peer, True, raw)          # BlueZ only delivers writes on an encrypted link
        on_glib(peripheral.send_reply, reply)
        push_status(force=True)

    def tick():
        core.tick()
        push_status()

    peripheral = Peripheral("Determ-" + socket.gethostname()[-6:],
                            on_connect=lambda peer: work.put(lambda: connected(peer)),
                            on_disconnect=lambda peer: work.put(lambda: disconnected(peer)),
                            on_command=lambda peer, raw: work.put(lambda: command(peer, raw)))

    def worker():
        while True:
            job = work.get()
            try:
                job()
            except Exception as e:
                log("job failed:", repr(e))

    def ticker():
        while True:
            time.sleep(1)
            if work.qsize() < 3:
                work.put(tick)

    filt = Mahony()

    def motion():
        got = False
        for sample in camera.imu_samples():
            filt.update(*sample)
            got = True
        if got and peripheral.wants_motion:
            peripheral.send_motion(pack_motion(*filt.quat()))
        return True

    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=ticker, daemon=True).start()
    GLib.timeout_add(100, motion)
    log("starting, recordings in", REC_ROOT)
    peripheral.run()


if __name__ == "__main__":
    main()
