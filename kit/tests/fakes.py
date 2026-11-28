"""Test doubles for the kit agent's hardware edges."""
from kit.agent.core import CameraError, WifiError


class FakeClock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


class FakeCamera:
    def __init__(self):
        self.ready = False
        self.fail = None                 # reason string: acquire() raises CameraError(reason)
        self.acquires = self.releases = 0
        self.recording = None
        self.frames = self.bytes = 0
        self.exposures = []

    def set_exposure(self, ms):
        self.exposures.append(ms)

    def acquire(self):
        if self.fail:
            raise CameraError(self.fail)
        self.acquires += 1
        self.ready = True

    def release(self):
        self.releases += 1
        self.ready = False

    def start(self, name):
        self.recording, self.frames, self.bytes = name, 0, 0

    def stop(self):
        self.recording = None

    def progress(self):
        return (self.frames, self.bytes) if self.recording else None


class FakeWifi:
    def __init__(self):
        self.joined = []
        self.fail = None
        self.lets_in = True
        self.state = ("Studio", "172.20.10.3", True)

    def networks(self):
        return [{"ssid": "Studio", "signal": 61, "kind": "password", "known": True}]

    def join(self, ssid, password=None):
        if self.fail:
            raise WifiError(self.fail)
        self.joined.append((ssid, password))
        return self.lets_in

    def status(self):
        return self.state


class FakeMesher:
    def __init__(self):
        self.available, self.started, self.cancelled, self.job, self.error, self.done = True, [], 0, None, None, set()

    def start(self, name):
        self.started.append(name)
        self.job = {"name": name, "percent": 0, "stage": "Starting"}

    def cancel(self):
        self.cancelled += 1
        self.job = None

    def state(self):
        return self.job

    def has(self, name):
        return name in self.done
