import subprocess

import pytest

from kit.agent.core import WifiError
from kit.agent.wifi import NmWifi


class FakeNm:
    """Stands in for subprocess.run: records every argv and answers like nmcli."""

    def __init__(self, connect=(0, "Device 'wlan0' successfully activated."), active="OldNet", saved=("OldNet",),
                 connectivity="full", ip="172.20.10.3/28", seen="", up=(0, "Connection successfully activated")):
        self.calls, self.connect, self.active, self.saved = [], connect, active, list(saved)
        self.seen, self.up = seen, up
        self.timeouts = []
        self.connectivity, self.ip = connectivity, ip

    def __call__(self, argv, **kw):
        assert isinstance(argv, list) and all(isinstance(a, str) for a in argv), "must be an argv list, never a shell string"
        assert not kw.get("shell")
        self.calls.append(argv)
        self.timeouts.append(kw.get("timeout"))
        rc, out = 0, ""
        if "show" in argv and "device" in argv:
            out = "GENERAL.CONNECTION:%s\nIP4.ADDRESS[1]:%s\n" % (self.active or "--", self.ip) if self.active else "GENERAL.CONNECTION:--\n"
        elif "CONNECTIVITY" in argv:
            out = self.connectivity + "\n"
        elif "connection" in argv and "show" in argv:
            out = "".join(n + ":802-11-wireless\n" for n in self.saved) + "Wired connection 1:802-3-ethernet\n"
        elif "connection" in argv and "add" in argv:
            self.saved.append(argv[argv.index("con-name") + 1])
        elif "connection" in argv and "up" in argv:
            rc, out = self.up.pop(0) if isinstance(self.up, list) else self.up
        elif "list" in argv:
            out = self.seen
        elif "connect" in argv:
            rc, out = self.connect.pop(0) if isinstance(self.connect, list) else self.connect
            if rc == 0:
                self.active = argv[argv.index("connect") + 1]
        return subprocess.CompletedProcess(argv, rc, stdout=out, stderr="")

    def find(self, *words):
        return [c for c in self.calls if all(w in c for w in words)]


def test_join_success_argv():
    nm = FakeNm()
    NmWifi(run=nm, spawn=lambda fn: fn()).join("Studio", "secret12")
    assert nm.find("connect") == [["nmcli", "--wait", "15", "device", "wifi", "connect", "Studio", "password", "secret12",
                                   "ifname", "wlan0"]]
    assert nm.find("connection", "up") == [] and nm.find("connection", "delete") == []


def test_wrong_password_maps_and_restores_previous():
    nm = FakeNm(connect=(4, "Error: Connection activation failed: (7) Secrets were required, but not provided."))
    with pytest.raises(WifiError, match="^wrong password$"):
        NmWifi(run=nm, spawn=lambda fn: fn()).join("Studio", "badbadbad")
    assert nm.find("connection", "up", "OldNet")
    assert nm.find("connection", "delete", "Studio"), "the half-made profile for the failed network is removed"




def test_other_failure_reports_nmcli_last_line():
    nm = FakeNm(connect=(1, "noise\nError: Timeout 25 sec expired."))
    with pytest.raises(WifiError, match=r"^could not join: Error: Timeout 25 sec expired\.$"):
        NmWifi(run=nm, spawn=lambda fn: fn()).join("Studio", "secret12")


def test_failed_join_keeps_a_profile_that_already_existed():
    nm = FakeNm(connect=(4, "Error: Secrets were required, but not provided."), saved=("OldNet", "Studio"))
    with pytest.raises(WifiError):
        NmWifi(run=nm, spawn=lambda fn: fn()).join("Studio", "badbadbad")
    assert nm.find("connection", "delete") == []


def test_failure_with_no_previous_network_does_not_try_to_restore():
    nm = FakeNm(connect=(1, "Error: the radio is switched off."), active=None)
    with pytest.raises(WifiError, match="^could not join: Error: the radio is switched off.$"):
        NmWifi(run=nm, spawn=lambda fn: fn()).join("x", "secret12")
    assert nm.find("connection", "up") == []


def test_password_with_quotes_and_spaces_is_one_argv_item():
    nm = FakeNm()
    pw = "it's \"my\" pass; rm -rf / $(x)"
    NmWifi(run=nm, spawn=lambda fn: fn()).join("My Phone's Hotspot", pw)
    argv = nm.find("connect")[0]
    assert argv[argv.index("password") + 1] == pw and argv[argv.index("connect") + 1] == "My Phone's Hotspot"


def test_ssid_that_looks_like_an_option_is_refused():
    nm = FakeNm()
    with pytest.raises(WifiError):
        NmWifi(run=nm, spawn=lambda fn: fn()).join("--help", "secret12")
    assert nm.find("connect") == []


def test_nmcli_hanging_is_treated_as_not_on_yet_and_nothing_raw_escapes():
    def hang(argv, **kw):
        if "connect" in argv:
            raise subprocess.TimeoutExpired(argv, 30)
        return FakeNm()(argv, **kw)
    jobs = []
    assert NmWifi(run=hang, spawn=jobs.append).join("Studio", "secret12") is False      # not on yet; no raw error escapes
    assert len(jobs) == 1, "it carries on trying in the background"


def test_status_parses_ssid_ip():
    assert NmWifi(run=FakeNm(active="Studio")).status() == ("Studio", "172.20.10.3", True)


def test_status_online_false_when_connectivity_limited():
    assert NmWifi(run=FakeNm(active="Studio", connectivity="limited")).status() == ("Studio", "172.20.10.3", False)


def test_status_when_not_connected():
    assert NmWifi(run=FakeNm(active=None, connectivity="none")).status() == (None, None, False)


def test_status_while_still_joining_is_not_on_wifi():
    """NetworkManager names the network as soon as it starts trying. Without an address the kit is not on it."""
    nm = FakeNm(active="Studio", ip="")
    assert NmWifi(run=nm, spawn=lambda fn: fn()).status() == (None, None, True)       # internet may still come through the cable


NOT_FOUND = (10, "Error: No network with SSID 'Studio' found.")


def test_not_found_looks_again_before_giving_up():
    """An iPhone only announces its hotspot for a short while, so the kit's list of networks is often stale."""
    nm, naps = FakeNm(connect=[NOT_FOUND, (0, "Device 'wlan0' successfully activated.")]), []
    NmWifi(run=nm, sleep=naps.append, spawn=lambda fn: fn()).join("Studio", "secret12")
    assert nm.find("rescan") == [["nmcli", "device", "wifi", "rescan", "ifname", "wlan0"]]
    assert naps == [4] and len(nm.find("connect")) == 2
    assert nm.calls.index(nm.find("rescan")[0]) > nm.calls.index(nm.find("connect")[0])




SEEN = ("Neighbours:77:WPA2\nCafe_Guest:70:\nCampus:70:WPA2 802.1X\nNeighbours:42:WPA2\n:42:WPA2\n"
        "Caf\\:e 5G:55:WPA2 WPA3\nStudio:61:WPA2\n")


def test_networks_lists_what_is_in_range_and_what_the_kit_remembers():
    nm = FakeNm(seen=SEEN, saved=("Studio", "Home"))
    nets = NmWifi(run=nm, sleep=lambda s: None, spawn=lambda fn: fn()).networks()
    assert nm.find("rescan"), "looks afresh first"
    assert nets == [
        {"ssid": "Studio", "signal": 61, "kind": "password", "known": True},
        {"ssid": "Home", "signal": 0, "kind": "password", "known": True},       # remembered but not in range now
        {"ssid": "Neighbours", "signal": 77, "kind": "password", "known": False},
        {"ssid": "Cafe_Guest", "signal": 70, "kind": "open", "known": False},
        {"ssid": "Campus", "signal": 70, "kind": "login", "known": False},
        {"ssid": "Caf:e 5G", "signal": 55, "kind": "password", "known": False},
    ]


def test_networks_is_capped():
    nm = FakeNm(seen="".join("Net%02d:%d:WPA2\n" % (i, 90 - i) for i in range(40)), saved=())
    assert len(NmWifi(run=nm, sleep=lambda s: None, spawn=lambda fn: fn()).networks()) == 15


def test_join_a_remembered_network_needs_no_password():
    nm = FakeNm(saved=("OldNet", "Studio"))
    NmWifi(run=nm, spawn=lambda fn: fn()).join("Studio")
    assert nm.find("connection", "up") == [["nmcli", "--wait", "15", "connection", "up", "id", "Studio", "ifname", "wlan0"]]
    assert nm.find("connect") == []


def test_join_a_remembered_network_looks_again_when_it_is_not_in_range_yet():
    gone = (10, "Error: Connection activation failed: No suitable device found for this connection.")
    nm, naps = FakeNm(saved=("OldNet", "Studio"), up=[gone, (0, "ok")]), []
    NmWifi(run=nm, sleep=naps.append, spawn=lambda fn: fn()).join("Studio")
    assert nm.find("rescan") and naps == [4] and len(nm.find("connection", "up", "Studio")) == 2




def test_join_a_remembered_network_whose_password_changed():
    nm = FakeNm(saved=("OldNet", "Studio"), up=[(4, "Error: Connection activation failed: (7) Secrets were required, but not provided."), (0, "ok")])
    with pytest.raises(WifiError, match="^the saved password no longer works: enter it again$"):
        NmWifi(run=nm, spawn=lambda fn: fn()).join("Studio")


def test_join_an_open_network_without_a_password():
    nm = FakeNm(saved=("OldNet",))
    NmWifi(run=nm, spawn=lambda fn: fn()).join("Cafe")
    assert nm.find("connect") == [["nmcli", "--wait", "15", "device", "wifi", "connect", "Cafe", "ifname", "wlan0"]]





GONE = (10, "Error: Connection activation failed: No suitable device found for this connection.")
KICKED = (3, "Error: Timeout expired (25 seconds)")


class Later:
    """Collects the background work join() hands off, so a test can run it when it chooses."""
    def __init__(self):
        self.jobs, self.now = [], 0.0
    def spawn(self, fn):
        self.jobs.append(fn)
    def sleep(self, s):
        self.now += s
    def clock(self):
        return self.now


def wifi(nm, later):
    return NmWifi(run=nm, sleep=later.sleep, spawn=later.spawn, clock=later.clock)


def test_join_returns_true_when_the_kit_is_on_the_network():
    assert NmWifi(run=FakeNm(saved=("OldNet", "Studio"))).join("Studio") is True


def test_a_phone_that_keeps_dropping_the_kit_is_tried_again_in_the_background():
    """An iPhone only lets a new device onto its hotspot while its Personal Hotspot screen is open, and the person
    cannot have that open and this app at once. So the kit keeps trying by itself after the app has been answered."""
    later = Later()
    nm = FakeNm(saved=("OldNet", "Studio"), up=[KICKED, KICKED, KICKED, (0, "ok")])
    assert wifi(nm, later).join("Studio") is False            # not on yet: the app tells the person what to do
    assert nm.find("connection", "down") == [] and nm.find("connection", "delete") == []
    assert len(later.jobs) == 1
    later.jobs[0]()
    assert len(nm.find("connection", "up", "Studio")) == 4, "kept trying until the phone let it in"
    assert nm.find("connection", "up", "OldNet") == []


def test_background_tries_stop_after_three_minutes_and_go_back_to_the_old_network():
    later = Later()
    nm = FakeNm(saved=("OldNet", "Studio"), up=KICKED)
    assert wifi(nm, later).join("Studio") is False
    later.jobs[0]()
    assert 170 <= later.now <= 200
    assert nm.find("connection", "down", "Studio") and nm.find("connection", "up", "OldNet")
    assert nm.find("connection", "delete") == [], "still remembered for next time"


def test_a_network_out_of_range_is_remembered_with_its_password_and_tried_in_the_background():
    later = Later()
    nm = FakeNm(saved=("OldNet",), connect=NOT_FOUND, up=[GONE, (0, "ok")])
    assert wifi(nm, later).join("Studio", "secret12") is False
    assert nm.find("connection", "add") == [["nmcli", "connection", "add", "type", "wifi", "ifname", "wlan0", "con-name", "Studio",
                                             "ssid", "Studio", "wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", "secret12"]]
    later.jobs[0]()
    assert len(nm.find("connection", "up", "Studio")) == 2


def test_a_newer_join_replaces_the_one_being_tried():
    later = Later()
    nm = FakeNm(saved=("OldNet", "Studio", "Home"), up=[KICKED, (0, "ok"), KICKED])
    w = wifi(nm, later)
    assert w.join("Studio") is False
    assert w.join("Home") is True
    later.jobs[0]()
    assert len(nm.find("connection", "up", "Studio")) == 1, "the older one gives up at once"


def test_a_wrong_saved_password_found_in_the_background_stops_the_tries():
    later = Later()
    nm = FakeNm(saved=("OldNet", "Studio"), up=[KICKED, (4, "Error: Connection activation failed: (7) Secrets were required, but not provided."), (0, "ok")])
    wifi(nm, later).join("Studio")
    later.jobs[0]()
    assert len(nm.find("connection", "up", "Studio")) == 2


def test_join_answers_before_the_phone_stops_waiting():
    """The app waits 35 s for a reply. Worst case here: the network is missing, the kit looks again and retries."""
    later = Later()
    nm = FakeNm(saved=("OldNet",), connect=NOT_FOUND)
    with pytest.raises(WifiError):
        wifi(nm, later).join("Cafe")                          # no password and not remembered: ends in an error
    blocking = [t for call, t in zip(nm.calls, nm.timeouts) if "connect" in call] 
    assert sum(blocking) + later.now <= 32, (blocking, later.now)


def test_going_back_to_the_old_network_does_not_hold_up_the_answer():
    later = Later()
    nm = FakeNm(connect=(4, "Error: Connection activation failed: (7) Secrets were required, but not provided."))
    with pytest.raises(WifiError, match="^wrong password$"):
        wifi(nm, later).join("Studio", "badbadbad")
    assert nm.find("connection", "up", "OldNet") == [], "not yet: that can take half a minute"
    later.jobs[0]()
    assert nm.find("connection", "up", "OldNet")
