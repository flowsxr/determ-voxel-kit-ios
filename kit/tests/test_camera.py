import json
import socket
import struct
import subprocess
import time

import pytest

from kit.agent.camera import CAPTURE, DockerCamera, FLOWBIT, MAC_STREAM
from kit.agent.core import CameraError


class FakeDocker:
    """Stands in for subprocess.run and for the socket to the capture process."""

    def __init__(self, running=(FLOWBIT,), capture_starts=True, logs="I capture ready on port 8771"):
        self.calls, self.running, self.capture_starts, self.logs = [], set(running), capture_starts, logs
        self.peer = None                       # our end of the capture socket

    def run(self, argv, **kw):
        assert isinstance(argv, list) and not kw.get("shell")
        self.calls.append(argv)
        out = ""
        if argv[:2] == ["docker", "ps"]:
            out = "".join(n + "\n" for n in sorted(self.running))
        elif argv[:2] == ["docker", "run"]:
            if self.capture_starts:
                self.running.add(CAPTURE)
        elif argv[1] in ("stop", "kill", "rm"):
            for n in argv[2:]:
                if n == MAC_STREAM and n in self.running:
                    self.running.add(FLOWBIT)   # the Mac tool's wrapper restarts Flowbit when its streamer dies
                self.running.discard(n)
        elif argv[:2] == ["docker", "start"]:
            self.running.update(argv[2:])
        elif argv[:2] == ["docker", "logs"]:
            out = self.logs
        return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")

    def connect(self, addr, timeout=None):
        if CAPTURE not in self.running:
            raise ConnectionRefusedError()
        ours, theirs = socket.socketpair()
        self.peer = ours
        return theirs

    def send(self, kind, payload):
        self.peer.sendall(kind + struct.pack("<I", len(payload)) + payload)

    def did(self, *words):
        return [c for c in self.calls if all(w in c for w in words)]


def make(tmp_path, **kw):
    d = FakeDocker(**kw)
    cam = DockerCamera(str(tmp_path), run=d.run, connect=d.connect, sleep=lambda s: None, start_timeout=0.3)
    return d, cam


def wait_for(cond, seconds=2):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_acquire_stops_flowbit_and_remembers(tmp_path):
    d, cam = make(tmp_path)
    cam.acquire()
    assert cam.ready and FLOWBIT not in d.running and CAPTURE in d.running
    run = d.did("docker", "run")[0]
    assert "--name" in run and run[run.index("--name") + 1] == CAPTURE
    assert "%s:%s" % (tmp_path, tmp_path) in run, "recordings folder is mounted into the container"
    cam.release()
    assert not cam.ready and CAPTURE not in d.running and FLOWBIT in d.running


def test_mac_streamer_is_stopped_and_flowbit_its_wrapper_restarts_is_stopped_too(tmp_path):
    d, cam = make(tmp_path, running=(MAC_STREAM,))
    cam.acquire()
    assert d.running == {CAPTURE}
    cam.release()
    assert d.running == {FLOWBIT}, "the kit rests with the vendor client running"


def test_release_restarts_nothing_if_nothing_was_running(tmp_path):
    d, cam = make(tmp_path, running=())
    cam.acquire(); cam.release()
    assert d.running == set() and d.did("docker", "start") == []


def test_acquire_maps_no_camera_error_and_restores(tmp_path):
    d, cam = make(tmp_path, capture_starts=False, logs="noise\nE no camera found")
    with pytest.raises(CameraError, match=r"^camera not found \(is the USB cable seated\?\)$"):
        cam.acquire()
    assert not cam.ready and FLOWBIT in d.running


def test_acquire_maps_busy_and_other_errors(tmp_path):
    d, cam = make(tmp_path, capture_starts=False, logs="E uvc open failed: Device or resource busy")
    with pytest.raises(CameraError, match="^camera busy$"):
        cam.acquire()
    d, cam = make(tmp_path, capture_starts=False, logs="Traceback\nOSError: libOrbbecSDK.so.2.9.3: cannot open")
    with pytest.raises(CameraError, match=r"^capture did not start: OSError: libOrbbecSDK.so.2.9.3: cannot open$"):
        cam.acquire()


def test_acquire_twice_is_one_container(tmp_path):
    d, cam = make(tmp_path)
    cam.acquire(); cam.acquire()
    assert len(d.did("docker", "run")) == 1


def test_start_stop_progress_and_streams(tmp_path):
    d, cam = make(tmp_path)
    cam.acquire()
    assert cam.progress() is None
    cam.start("rec_20261128_120000")
    assert d.peer.recv(100) == b"start rec_20261128_120000\n"
    d.send(b"P", json.dumps({"rec": "rec_20261128_120000", "frames": 90, "bytes": 5_000_000}).encode())
    assert wait_for(lambda: cam.progress() == (90, 5_000_000))
    d.send(b"J", b"\xff\xd8jpeg")
    d.send(b"M", struct.pack("<BQfff", 4, 123, 0.0, -9.8, 0.1) + struct.pack("<BQfff", 5, 124, 0.5, 0.0, 0.0))
    assert wait_for(lambda: cam.latest_jpeg() == b"\xff\xd8jpeg")
    got = []                                 # the motion record is sent after the picture and may land a moment later
    assert wait_for(lambda: got.extend(cam.imu_samples()) or len(got) == 2)
    assert [(g[0], g[1]) for g in got] == [(4, 123), (5, 124)] and abs(got[0][3] + 9.8) < 1e-5
    assert list(cam.imu_samples()) == [], "samples are handed out once"
    d.send(b"P", json.dumps({"rec": None, "frames": 0, "bytes": 0}).encode())
    cam.stop()
    assert d.peer.recv(100) == b"stop\n"
    assert cam.progress() is None


def test_capture_dying_marks_camera_not_ready(tmp_path):
    d, cam = make(tmp_path)
    cam.acquire()
    d.peer.close()
    assert wait_for(lambda: not cam.ready)
    assert cam.progress() is None and cam.latest_jpeg() is None


def test_background_acquire_returns_at_once_and_becomes_ready(tmp_path):
    d = FakeDocker()
    gate = __import__("threading").Event()
    def slow_connect(addr, timeout=None):
        gate.wait(2)
        return d.connect(addr, timeout)
    cam = DockerCamera(str(tmp_path), run=d.run, connect=slow_connect, sleep=lambda s: None, start_timeout=3, background=True)
    t = time.time()
    cam.acquire()
    assert time.time() - t < 0.5 and not cam.ready
    cam.acquire()                                     # asking again while it is starting changes nothing
    gate.set()
    assert wait_for(lambda: cam.ready)
    assert len(d.did("docker", "run")) == 1


def test_background_failure_is_raised_by_the_next_acquire_then_retried(tmp_path):
    d = FakeDocker(capture_starts=False, logs="E no camera found")
    cam = DockerCamera(str(tmp_path), run=d.run, connect=d.connect, sleep=lambda s: None, start_timeout=0.2, background=True)
    cam.acquire()
    assert wait_for(lambda: not cam.starting)
    with pytest.raises(CameraError, match="camera not found"):
        cam.acquire()
    d.capture_starts = True
    cam.acquire()
    assert wait_for(lambda: cam.ready)


def test_release_during_background_start_does_not_leave_a_capture_running(tmp_path):
    d = FakeDocker()
    gate = __import__("threading").Event()
    def slow_connect(addr, timeout=None):
        gate.wait(2)
        return d.connect(addr, timeout)
    cam = DockerCamera(str(tmp_path), run=d.run, connect=slow_connect, sleep=lambda s: None, start_timeout=3, background=True)
    cam.acquire()
    cam.release()
    gate.set()
    assert wait_for(lambda: not cam.starting)
    assert not cam.ready and CAPTURE not in d.running and FLOWBIT in d.running


def test_container_is_kept_after_exit_so_its_log_can_be_read(tmp_path):
    d, cam = make(tmp_path)
    cam.acquire()
    run = d.did("docker", "run")[0]
    assert "--rm" not in run
    assert d.did("docker", "rm", "-f", CAPTURE), "the old container is removed before a new one starts"


def test_camera_held_by_another_program_reads_as_busy(tmp_path):
    d, cam = make(tmp_path, capture_starts=False,
                  logs="E ob_device_list_get_device: uvc_open failed: [Path: 2-3-2.2, Return Code: -6]")
    with pytest.raises(CameraError, match="^camera busy$"):
        cam.acquire()


def test_depth_pictures_are_kept_like_colour_ones(tmp_path):
    d, cam = make(tmp_path)
    cam.acquire()
    assert cam.latest_depth() is None
    d.send(b"D", b"\x01\x02\x03" * 10)
    assert wait_for(lambda: cam.latest_depth() == b"\x01\x02\x03" * 10)
    d.peer.close()
    assert wait_for(lambda: cam.latest_depth() is None)


def test_exposure_command_and_3d_data_from_the_capture(tmp_path):
    d, cam = make(tmp_path)
    cam.acquire()
    cam.set_exposure(2.5)
    assert d.peer.recv(100) == b"exposure 2.5\n"
    cam.set_exposure(None)
    assert d.peer.recv(100) == b"exposure auto\n"
    assert cam.calibration() is None and cam.latest_depth_raw() is None
    d.send(b"H", json.dumps({"depth": {"w": 640, "h": 576}}).encode())
    d.send(b"Z", struct.pack("<HH", 320, 288) + b"\x10\x00" * (320 * 288))
    assert wait_for(lambda: cam.latest_depth_raw() is not None)
    assert cam.calibration() == {"depth": {"w": 640, "h": 576}}
    w, h, raw = cam.latest_depth_raw()
    assert (w, h, len(raw)) == (320, 288, 320 * 288 * 2)


def test_an_error_from_the_camera_does_not_outlive_what_it_was_about(tmp_path):
    """One refused exposure must not sit on the phone's screen as a red line until the kit is restarted."""
    d, cam = make(tmp_path)
    cam.acquire()
    d.send(b"E", b"exposure: not supported")
    assert wait_for(lambda: cam.last_error == "exposure: not supported")
    cam.set_exposure(5.0)
    assert cam.last_error is None, "a new exposure request clears the complaint about the last one"
    d.send(b"E", b"recording stopped: disk")
    assert wait_for(lambda: cam.last_error == "recording stopped: disk")
    cam.start("rec_20261128_120000")
    assert cam.last_error is None, "so does starting a new recording"
    d.send(b"E", b"something")
    assert wait_for(lambda: cam.last_error == "something")
    cam.release()
    assert cam.last_error is None, "and so does letting the camera go"
