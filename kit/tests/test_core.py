import json
import os
import re

import pytest

from kit.agent.core import Core, MAX_SECONDS, MIN_START_MB, STOP_MB, VERSION
from kit.tests.fakes import FakeMesher, FakeCamera, FakeClock, FakeWifi

A, B = "AA:AA:AA:AA:AA:AA", "BB:BB:BB:BB:BB:BB"


class Rig:
    def __init__(self, tmp_path):
        self.cam, self.wifi, self.clock, self.mesher = FakeCamera(), FakeWifi(), FakeClock(), FakeMesher()
        self.free = 100_000
        self.root = str(tmp_path / "recordings")
        os.makedirs(self.root)
        self.core = Core(self.cam, self.wifi, self.root, clock=self.clock, disk_free_mb=lambda: self.free, mesher=self.mesher)
        self.n = 0

    def cmd(self, peer, cmd, encrypted=True, **args):
        self.n += 1
        return json.loads(self.core.handle(peer, encrypted, json.dumps(dict({"id": self.n, "cmd": cmd}, **args)).encode()))

    def record(self, peer=A, seconds=10, mb=30):
        """Start a recording, let the fake camera write some files, and return its name."""
        assert self.cmd(peer, "record_start")["ok"]
        name = self.core.status()["rec"]["name"]
        d = os.path.join(self.root, name)
        os.makedirs(os.path.join(d, "color"), exist_ok=True)
        with open(os.path.join(d, "depth.bin"), "wb") as f:
            f.truncate(mb * 1_000_000)
        self.cam.frames, self.cam.bytes = seconds * 30, mb * 1_000_000
        self.clock.advance(seconds)
        return name


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def test_connect_acquires_camera_disconnect_releases(rig):
    rig.core.on_connect(A)
    assert rig.cam.acquires == 1 and rig.core.status()["camera"] is True
    rig.core.on_disconnect(A)
    assert rig.cam.releases == 1 and rig.core.status()["camera"] is False


def test_second_phone_does_not_acquire_twice_and_camera_stays_until_last_leaves(rig):
    rig.core.on_connect(A); rig.core.on_connect(B)
    assert rig.cam.acquires == 1
    rig.core.on_disconnect(A)
    assert rig.cam.releases == 0
    rig.core.on_disconnect(B)
    assert rig.cam.releases == 1


def test_disconnect_while_recording_keeps_camera_and_recording(rig):
    rig.core.on_connect(A)
    rig.record()
    rig.core.on_disconnect(A)
    assert rig.cam.releases == 0 and rig.cam.recording is not None
    assert rig.core.status()["state"] == "recording"


def test_release_after_recording_ends_with_no_phone(rig):
    rig.core.on_connect(A)
    rig.record()
    rig.core.on_disconnect(A)
    rig.clock.advance(MAX_SECONDS)
    rig.core.tick()
    assert rig.cam.recording is None and rig.cam.releases == 1


def test_record_start_stop(rig):
    rig.core.on_connect(A)
    name = rig.record(seconds=10, mb=30)
    s = rig.core.status()
    assert s["state"] == "recording" and re.fullmatch(r"rec_\d{8}_\d{6}", name)
    assert s["rec"] == {"name": name, "seconds": 10, "frames": 300, "mb": 30}
    assert rig.cmd(A, "record_stop")["ok"]
    assert rig.core.status()["state"] == "idle" and rig.core.status()["rec"] is None
    assert rig.cmd(A, "recordings")["recordings"] == [{"name": name, "seconds": 10, "mb": 30, "mesh": False}]


def test_recordings_newest_first_and_survive_a_restart(rig):
    rig.core.on_connect(A)
    first = rig.record(seconds=5); rig.cmd(A, "record_stop")
    rig.clock.advance(60)
    second = rig.record(seconds=7); rig.cmd(A, "record_stop")
    fresh = Core(rig.cam, rig.wifi, rig.root, clock=rig.clock, disk_free_mb=lambda: rig.free)
    names = [r["name"] for r in json.loads(fresh.handle(A, True, b'{"id":1,"cmd":"recordings"}'))["recordings"]]
    assert names == [second, first]


def test_record_start_twice_is_refused(rig):
    rig.core.on_connect(A)
    rig.record()
    r = rig.cmd(A, "record_start")
    assert r["ok"] is False and "already recording" in r["error"]


def test_record_stop_when_idle_is_refused(rig):
    rig.core.on_connect(A)
    r = rig.cmd(A, "record_stop")
    assert r["ok"] is False and "not recording" in r["error"]


def test_auto_stop_at_300s(rig):
    rig.core.on_connect(A)
    rig.record(seconds=10)
    rig.clock.advance(MAX_SECONDS - 10 - 1)
    rig.core.tick()
    assert rig.core.status()["state"] == "recording"
    rig.clock.advance(2)
    rig.core.tick()
    assert rig.core.status()["state"] == "idle" and rig.cam.recording is None


def test_start_refused_when_disk_low(rig):
    rig.core.on_connect(A)
    rig.free = MIN_START_MB - 1
    r = rig.cmd(A, "record_start")
    assert r["ok"] is False and "not enough space" in r["error"]
    assert rig.cam.recording is None


def test_recording_stops_when_disk_falls_below_500(rig):
    rig.core.on_connect(A)
    rig.record()
    rig.free = STOP_MB - 1
    rig.core.tick()
    s = rig.core.status()
    assert s["state"] == "idle" and rig.cam.recording is None
    assert "disk is full" in s["error"]


def test_start_refused_without_camera(rig):
    rig.cam.fail = "camera not found (is the USB cable seated?)"
    rig.core.on_connect(A)
    s = rig.core.status()
    assert s["camera"] is False and s["state"] == "error" and "camera not found" in s["error"]
    r = rig.cmd(A, "record_start")
    assert r["ok"] is False and "camera not found" in r["error"]


def test_camera_is_retried_on_tick_and_error_clears(rig):
    rig.cam.fail = "camera busy"
    rig.core.on_connect(A)
    rig.cam.fail = None
    rig.clock.advance(5)
    rig.core.tick()
    s = rig.core.status()
    assert s["camera"] is True and s["state"] == "idle" and s["error"] is None


def test_second_phone_cannot_stop_or_delete(rig):
    rig.core.on_connect(A); rig.core.on_connect(B)
    name = rig.record(peer=A)
    for r in (rig.cmd(B, "record_stop"), rig.cmd(B, "delete", name=name)):
        assert r["ok"] is False and r["error"] == "another phone started this recording"
    assert rig.cmd(B, "recordings")["ok"] is True
    assert rig.core.status()["state"] == "recording"


def test_owner_reconnect_can_stop(rig):
    rig.core.on_connect(A)
    rig.record(peer=A)
    rig.core.on_disconnect(A)
    rig.core.on_connect(A)
    assert rig.cmd(A, "record_stop")["ok"] is True


def test_wifi_join_requires_encryption(rig):
    r = rig.cmd(A, "wifi_join", encrypted=False, ssid="Studio", password="secret")
    assert r["ok"] is False and r["error"] == "pair with the kit first"
    assert rig.wifi.joined == []


def test_wifi_join_ok_and_error_passed_through_plainly(rig):
    assert rig.cmd(A, "wifi_join", ssid="Studio", password="se cret")["ok"] is True
    assert rig.wifi.joined == [("Studio", "se cret")]
    rig.wifi.fail = "wrong password"
    r = rig.cmd(A, "wifi_join", ssid="Studio", password="x")
    assert r == {"id": r["id"], "ok": False, "error": "wrong password"}


def test_wifi_join_without_a_password_is_for_remembered_and_open_networks(rig):
    assert rig.cmd(A, "wifi_join", ssid="Studio")["ok"] is True
    assert rig.wifi.joined == [("Studio", None)]


def test_wifi_join_says_whether_the_kit_is_on_yet(rig):
    assert rig.cmd(A, "wifi_join", ssid="Studio")["joined"] is True
    rig.wifi.lets_in = False                                  # the kit keeps trying in the background
    r = rig.cmd(A, "wifi_join", ssid="Studio")
    assert r["ok"] is True and r["joined"] is False


def test_wifi_scan_lists_networks_and_requires_encryption(rig):
    r = rig.cmd(A, "wifi_scan")
    assert r["ok"] is True and r["networks"] == [{"ssid": "Studio", "signal": 61, "kind": "password", "known": True}]
    r = rig.cmd(A, "wifi_scan", encrypted=False)
    assert r["ok"] is False and r["error"] == "pair with the kit first"


@pytest.mark.parametrize("args", [{}, {"ssid": ""}, {"ssid": 5, "password": "b"}, {"ssid": "a", "password": ""}, {"ssid": "a", "password": 7}])
def test_wifi_join_bad_arguments(rig, args):
    r = rig.cmd(A, "wifi_join", **args)
    assert r["ok"] is False and rig.wifi.joined == []


def test_delete_removes_a_finished_recording(rig):
    rig.core.on_connect(A)
    name = rig.record(); rig.cmd(A, "record_stop")
    assert rig.cmd(A, "delete", name=name)["ok"] is True
    assert not os.path.exists(os.path.join(rig.root, name))
    assert rig.cmd(A, "recordings")["recordings"] == []


@pytest.mark.parametrize("name", ["../x", "a/b", "..", "", "rec_1", 7, None, "/etc"])
def test_delete_only_inside_rec_root(rig, name, tmp_path):
    keep = tmp_path / "x"
    keep.mkdir()
    r = rig.cmd(A, "delete", name=name)
    assert r["ok"] is False and keep.exists()


def test_delete_active_recording_refused(rig):
    rig.core.on_connect(A)
    name = rig.record()
    r = rig.cmd(A, "delete", name=name)
    assert r["ok"] is False and "still recording" in r["error"]
    assert os.path.exists(os.path.join(rig.root, name))


def test_identify(rig):
    r = rig.cmd(A, "identify")
    assert r["ok"] is True and r["version"] == VERSION and r["name"].startswith("Determ-")


def test_bad_command_returns_error_reply_with_id_0(rig):
    r = json.loads(rig.core.handle(A, True, b"garbage"))
    assert r["id"] == 0 and r["ok"] is False


def test_status_has_exact_keys(rig):
    assert set(rig.core.status()) == {"state", "camera", "disk_free_mb", "wifi_ssid", "ip", "online", "rec",
                                      "error", "version", "preview_port", "exposure", "mesh", "mesh_error"}
    s = rig.core.status()
    assert (s["wifi_ssid"], s["ip"], s["online"]) == ("Studio", "172.20.10.3", True)
    assert s["preview_port"] == 8770 and s["disk_free_mb"] == 100_000 and s["version"] == VERSION


class SlowCamera(FakeCamera):
    """Like the real camera in background mode: acquire() returns at once and ready turns true later."""

    def acquire(self):
        self.acquires += 1


def test_camera_still_starting_is_not_an_error(tmp_path):
    rig = Rig(tmp_path)
    rig.cam = SlowCamera()
    rig.core = Core(rig.cam, rig.wifi, rig.root, clock=rig.clock, disk_free_mb=lambda: rig.free)
    rig.core.on_connect(A)
    s = rig.core.status()
    assert s["camera"] is False and s["state"] == "idle" and s["error"] is None
    r = rig.cmd(A, "record_start")
    assert r["ok"] is False and "camera is starting" in r["error"]
    rig.cam.ready = True
    assert rig.cmd(A, "record_start")["ok"] is True


def test_camera_error_stays_until_the_camera_is_really_ready(tmp_path):
    rig = Rig(tmp_path)
    rig.cam = SlowCamera()
    rig.core = Core(rig.cam, rig.wifi, rig.root, clock=rig.clock, disk_free_mb=lambda: rig.free)
    rig.cam.fail = "camera busy"
    FakeCamera.acquire  # the failing path is the base class's
    rig.cam.acquire = lambda: FakeCamera.acquire(rig.cam) if rig.cam.fail else SlowCamera.acquire(rig.cam)
    rig.core.on_connect(A)
    assert rig.core.status()["error"] == "camera busy"
    rig.cam.fail = None
    rig.clock.advance(5); rig.core.tick()            # a new attempt has started but is not ready yet
    assert rig.core.status()["error"] == "camera busy"
    rig.cam.ready = True
    rig.clock.advance(1); rig.core.tick()
    assert rig.core.status()["error"] is None and rig.core.status()["state"] == "idle"


def test_exposure_is_auto_until_set_then_reported_and_passed_to_the_camera(rig):
    rig.core.on_connect(A)
    assert rig.core.status()["exposure"] == "auto"
    assert rig.cmd(A, "exposure", mode="5")["ok"] is True
    assert rig.cam.exposures == [5.0] and rig.core.status()["exposure"] == "5"
    assert rig.cmd(A, "exposure", mode="auto")["ok"] is True
    assert rig.cam.exposures == [5.0, None] and rig.core.status()["exposure"] == "auto"


@pytest.mark.parametrize("mode", ["fast", "0", "-5", 5, None, "1000"])
def test_exposure_refuses_values_the_camera_does_not_offer(rig, mode):
    rig.core.on_connect(A)
    r = rig.cmd(A, "exposure", mode=mode)
    assert r["ok"] is False and rig.cam.exposures == []


def test_exposure_needs_the_camera_and_goes_back_to_auto_when_the_camera_restarts(rig):
    r = rig.cmd(A, "exposure", mode="10")
    assert r["ok"] is False and "camera" in r["error"]
    rig.core.on_connect(A)
    rig.cmd(A, "exposure", mode="10")
    rig.core.on_disconnect(A)                       # camera released; a fresh start is back on automatic
    rig.core.on_connect(A)
    assert rig.core.status()["exposure"] == "auto"


# ---- 3D models built on the kit ------------------------------------------------------------------------------

def _recorded(rig, name="rec_20261128_010203"):
    os.makedirs(os.path.join(rig.root, name))
    return name


def test_mesh_build_starts_the_builder_and_status_carries_its_progress(rig):
    name = _recorded(rig)
    assert rig.cmd(A, "mesh_build", name=name)["ok"] is True
    assert rig.mesher.started == [name]
    assert rig.core.status()["mesh"] == {"name": name, "percent": 0, "stage": "Starting"}


@pytest.mark.parametrize("args", [{}, {"name": "../etc"}, {"name": "rec_20261128_999999"}, {"name": 7}])
def test_mesh_build_needs_a_real_recording(rig, args):
    r = rig.cmd(A, "mesh_build", **args)
    assert r["ok"] is False and r["error"] == "no such recording" and rig.mesher.started == []


def test_mesh_build_is_refused_while_recording(rig):
    name = _recorded(rig)
    rig.cmd(A, "record_start")
    r = rig.cmd(A, "mesh_build", name=name)
    assert r["ok"] is False and r["error"] == "stop recording first" and rig.mesher.started == []


def test_starting_a_recording_stops_a_build_in_progress(rig):
    """Recording always wins: the build can be run again, the moment being scanned cannot."""
    rig.cmd(A, "mesh_build", name=_recorded(rig))
    assert rig.cmd(A, "record_start")["ok"] is True
    assert rig.mesher.cancelled == 1


def test_mesh_cancel(rig):
    rig.cmd(A, "mesh_build", name=_recorded(rig))
    assert rig.cmd(A, "mesh_cancel")["ok"] is True
    assert rig.mesher.cancelled == 1 and rig.core.status()["mesh"] is None


def test_recordings_say_which_have_a_model_and_status_carries_a_failure(rig):
    name = _recorded(rig)
    assert rig.cmd(A, "recordings")["recordings"][0]["mesh"] is False
    rig.mesher.done.add(name)
    assert rig.cmd(A, "recordings")["recordings"][0]["mesh"] is True
    rig.mesher.error = {"name": name, "text": "no surface came out of this recording"}
    assert rig.core.status()["mesh_error"] == {"name": name, "text": "no surface came out of this recording"}


def test_deleting_a_recording_that_is_being_built_stops_the_build(rig):
    name = _recorded(rig)
    rig.cmd(A, "mesh_build", name=name)
    assert rig.cmd(A, "delete", name=name)["ok"] is True
    assert rig.mesher.cancelled == 1


# ---- review fixes: the camera dying under a recording -------------------------------------------------------

def test_camera_dying_mid_recording_ends_it_and_says_so(rig):
    """Otherwise the phone shows a running timer for minutes while nothing is being saved."""
    name = rig.record()
    rig.cam.ready = False                                     # the capture process died
    rig.core.tick()
    s = rig.core.status()
    assert s["rec"] is None and s["state"] != "recording"
    assert s["error"] == "Recording stopped: the camera stopped working. What was saved is kept."
    assert os.path.exists(os.path.join(rig.root, name, "meta.json")), "the part that was saved is still listed properly"


def test_a_recording_the_camera_never_started_is_ended_after_a_few_seconds(rig):
    rig.cmd(A, "record_start")
    rig.cam.recording = None                                  # the capture process refused: it reports no recording
    rig.clock.t += 2
    rig.core.tick()
    assert rig.core.status()["rec"] is not None, "a moment's grace while the camera gets going"
    rig.clock.t += 5
    rig.core.tick()
    s = rig.core.status()
    assert s["rec"] is None and s["error"] == "Recording stopped: the camera stopped working. What was saved is kept."


def test_stopping_copes_with_a_camera_that_has_gone(rig):
    from kit.agent.core import CameraError
    rig.record()

    def gone():
        raise CameraError("capture is not running")
    rig.cam.stop = gone
    assert rig.cmd(A, "record_stop")["ok"] is True
    assert rig.core.status()["rec"] is None
