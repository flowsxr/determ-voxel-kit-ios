"""The kit's Bluetooth LE service, on BlueZ 5.53 over D-Bus. Needs root. Lessons behind every odd line here are in
kit/spike/RESULT.md. Python 3.8 with the dbus and gi modules that ship on the kit."""
import sys
import threading
import time
from typing import Callable

import dbus
import dbus.exceptions
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

from . import btreset, mgmt
from .protocol import Deframer, frame

SVC = "d37e0001-5c4a-4b1e-9f6a-0d5e7e2a5992"
CMD = "d37e0002-5c4a-4b1e-9f6a-0d5e7e2a5992"
STA = "d37e0003-5c4a-4b1e-9f6a-0d5e7e2a5992"
MOT = "d37e0004-5c4a-4b1e-9f6a-0d5e7e2a5992"
REP = "d37e0005-5c4a-4b1e-9f6a-0d5e7e2a5992"
BLUEZ, PROPS, OM = "org.bluez", "org.freedesktop.DBus.Properties", "org.freedesktop.DBus.ObjectManager"
CHRC, HCI = "org.bluez.GattCharacteristic1", "/org/bluez/hci0"
ROOT = "/determ"


def log(*a):
    print(time.strftime("%H:%M:%S"), "ble:", *a, file=sys.stderr, flush=True)


def peer_of(device_path) -> str:
    """/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF -> AA:BB:CC:DD:EE:FF"""
    return str(device_path).rsplit("dev_", 1)[-1].replace("_", ":")


class _Advert(dbus.service.Object):
    PATH = ROOT + "/adv0"

    def __init__(self, bus, name):
        super().__init__(bus, self.PATH)
        self.name = name

    @dbus.service.method(PROPS, in_signature="s", out_signature="a{sv}")
    def GetAll(self, iface):
        # Discoverable puts the Flags field in the advertisement; without it Apple devices ignore the kit.
        return {"Type": "peripheral", "ServiceUUIDs": dbus.Array([SVC], signature="s"),
                "LocalName": dbus.String(self.name), "Discoverable": dbus.Boolean(True)}

    @dbus.service.method("org.bluez.LEAdvertisement1")
    def Release(self):
        log("advertisement released by BlueZ")


class _Chrc(dbus.service.Object):
    def __init__(self, bus, key, uuid, flags, on_write=None, on_read=None):
        self.path = ROOT + "/svc0/" + key
        super().__init__(bus, self.path)
        self.uuid, self.flags, self.on_write, self.on_read = uuid, flags, on_write, on_read
        self.notifying = False

    def props(self):
        return {CHRC: {"Service": dbus.ObjectPath(ROOT + "/svc0"), "UUID": self.uuid,
                       "Flags": dbus.Array(self.flags, signature="s")}}

    @dbus.service.method(CHRC, in_signature="a{sv}", out_signature="ay")
    def ReadValue(self, opts):
        value = self.on_read() if self.on_read else b""
        return dbus.ByteArray(value[int(opts.get("offset", 0)):])

    @dbus.service.method(CHRC, in_signature="aya{sv}")
    def WriteValue(self, value, opts):
        if self.on_write:
            self.on_write(bytes(value), opts.get("device"))

    @dbus.service.method(CHRC)
    def StartNotify(self):
        self.notifying = True

    @dbus.service.method(CHRC)
    def StopNotify(self):
        self.notifying = False

    @dbus.service.signal(PROPS, signature="sa{sv}as")
    def PropertiesChanged(self, iface, changed, invalidated):
        pass

    def notify(self, value: bytes):
        if self.notifying:
            self.PropertiesChanged(CHRC, {"Value": dbus.ByteArray(value)}, [])


class _App(dbus.service.Object):
    def __init__(self, bus, chrcs):
        super().__init__(bus, ROOT)
        self.chrcs = chrcs

    @dbus.service.method(OM, out_signature="a{oa{sa{sv}}}")
    def GetManagedObjects(self):
        out = {dbus.ObjectPath(ROOT + "/svc0"): {"org.bluez.GattService1": {"UUID": SVC, "Primary": True}}}
        for c in self.chrcs:
            out[dbus.ObjectPath(c.path)] = c.props()
        return out


class _Agent(dbus.service.Object):
    """Accepts "Just Works" pairing: the kit has no screen or buttons."""
    PATH = ROOT + "/agent"

    def __init__(self, bus):
        super().__init__(bus, self.PATH)

    @dbus.service.method("org.bluez.Agent1", in_signature="os")
    def AuthorizeService(self, dev, uuid): pass

    @dbus.service.method("org.bluez.Agent1", in_signature="o")
    def RequestAuthorization(self, dev): pass

    @dbus.service.method("org.bluez.Agent1", in_signature="ou")
    def RequestConfirmation(self, dev, passkey): pass

    @dbus.service.method("org.bluez.Agent1")
    def Release(self): pass

    @dbus.service.method("org.bluez.Agent1")
    def Cancel(self): pass


class Peripheral:
    """on_connect(peer), on_disconnect(peer), on_command(peer, raw) are called on the GLib thread and must
    return quickly. Answer a command later with send_reply()."""

    def __init__(self, name: str, on_connect: Callable[[str], None], on_disconnect: Callable[[str], None],
                 on_command: Callable[[str, bytes], None]):
        dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
        self.name, self.on_connect, self.on_disconnect, self.on_command = name, on_connect, on_disconnect, on_command
        self.bus = dbus.SystemBus()
        self._status = b"{}"
        self._deframers = {}
        self._connected = set()
        self._registering = False
        self._ready = False                  # adapter set up and our service registered; False again if it goes
        self._watch = btreset.AdapterWatch()
        self._resetting = False
        self._said_waiting = False
        self._module = None                  # the Bluetooth driver, noted while the adapter works
        self.cmd = _Chrc(self.bus, "cmd", CMD, ["write-without-response", "encrypt-write"], on_write=self._written)
        self.sta = _Chrc(self.bus, "sta", STA, ["encrypt-read", "notify"], on_read=lambda: self._status)
        self.mot = _Chrc(self.bus, "mot", MOT, ["notify"])
        self.rep = _Chrc(self.bus, "rep", REP, ["notify"])
        self.app = _App(self.bus, [self.cmd, self.sta, self.mot, self.rep])
        self.adv = _Advert(self.bus, name)
        self.agent = _Agent(self.bus)

    # ---- called from the GLib thread ---------------------------------------------------------------------
    def set_status(self, payload: bytes) -> None:
        if payload != self._status:
            self._status = payload
        for f in frame(payload):
            self.sta.notify(f)

    def send_reply(self, payload: bytes) -> None:
        for f in frame(payload):
            self.rep.notify(f)

    def send_motion(self, value: bytes) -> None:
        self.mot.notify(value)

    @property
    def wants_motion(self) -> bool:
        return self.mot.notifying and bool(self._connected)

    def run(self) -> None:
        self.bus.add_signal_receiver(self._device_changed, dbus_interface=PROPS, signal_name="PropertiesChanged",
                                     arg0="org.bluez.Device1", path_keyword="path")
        self.bus.add_signal_receiver(self._interfaces_added, dbus_interface=OM, signal_name="InterfacesAdded")
        self.bus.add_signal_receiver(self._interfaces_removed, dbus_interface=OM, signal_name="InterfacesRemoved")
        self.bus.add_signal_receiver(self._bluez_owner, dbus_interface="org.freedesktop.DBus",
                                     signal_name="NameOwnerChanged", arg0=BLUEZ)
        self._try_start()
        GLib.timeout_add_seconds(5, lambda: self._try_start() or True)      # a no-op once set up
        GLib.timeout_add_seconds(15, self._health)
        GLib.MainLoop().run()

    # ---- set-up --------------------------------------------------------------------------------------------
    def _adapter_props(self):
        return dbus.Interface(self.bus.get_object(BLUEZ, HCI), PROPS)

    def _adapter_present(self) -> bool:
        try:
            self._adapter_props().GetAll("org.bluez.Adapter1")
            return True
        except dbus.exceptions.DBusException:
            return False

    def _try_start(self) -> bool:
        """Set up once the adapter is there. Returns True to be called again (GLib timer)."""
        if self._ready:
            return False
        if not self._adapter_present():
            self._adapter_missing()
            return True
        try:
            self._first_setup()
        except dbus.exceptions.DBusException as e:
            log("set-up failed, will retry:", e)
            return True
        self._ready = True
        return False

    def _adapter_missing(self):
        self._ready = False                  # after a driver reload the mgmt settings must be sent again
        if self._watch.seen(False):
            if not self._resetting:
                self._resetting = True
                threading.Thread(target=self._reset, daemon=True).start()
        elif not self._said_waiting:
            self._said_waiting = True
            log("waiting for the Bluetooth adapter")

    def _reset(self):
        try:
            btreset.reset(log, module=self._module)
        finally:
            self._resetting = False
        # bluetoothd restarting brings us back through _bluez_owner; the 5 s timer covers the rest.

    def _first_setup(self):
        for what, pkt in (("secure connections off", mgmt.set_secure_connections(0, False)),
                          ("advertising interval 100 ms", mgmt.set_advertising_interval(0, 100))):
            try:
                status = mgmt.send(pkt)
                log(what, "ok" if status == 0 else "refused, status %d" % status)
            except OSError as e:
                log(what, "failed:", e)
        props = self._adapter_props()
        props.Set("org.bluez.Adapter1", "Powered", dbus.Boolean(False))     # clears the kernel's stale advertising data
        time.sleep(1)
        self._register()
        self._module = btreset.driver_module() or self._module
        log("Bluetooth adapter ready, driver", self._module)

    def _register(self):
        """(Re)register agent, GATT service and advertisement. Safe to call again at any time."""
        if self._registering:
            return
        self._registering = True
        try:
            props = self._adapter_props()
            props.Set("org.bluez.Adapter1", "Powered", dbus.Boolean(True))
            time.sleep(1)
            props.Set("org.bluez.Adapter1", "Pairable", dbus.Boolean(True))
            am = dbus.Interface(self.bus.get_object(BLUEZ, "/org/bluez"), "org.bluez.AgentManager1")
            try:
                am.RegisterAgent(_Agent.PATH, "NoInputNoOutput")
            except dbus.exceptions.DBusException as e:
                if "AlreadyExists" not in str(e):
                    log("agent:", e)
            try:
                am.RequestDefaultAgent(_Agent.PATH)
            except dbus.exceptions.DBusException as e:
                log("default agent:", e)
            adapter = self.bus.get_object(BLUEZ, HCI)
            gatt = dbus.Interface(adapter, "org.bluez.GattManager1")
            advm = dbus.Interface(adapter, "org.bluez.LEAdvertisingManager1")
            for unregister, path in ((gatt.UnregisterApplication, ROOT), (advm.UnregisterAdvertisement, _Advert.PATH)):
                try:
                    unregister(path)
                except dbus.exceptions.DBusException:
                    pass
            gatt.RegisterApplication(ROOT, {}, reply_handler=lambda: log("service registered"),
                                     error_handler=lambda e: log("service registration FAILED:", e))
            advm.RegisterAdvertisement(_Advert.PATH, {}, reply_handler=lambda: log("advertising as", self.name),
                                       error_handler=lambda e: log("advertising FAILED:", e))
            for c in (self.cmd, self.sta, self.mot, self.rep):
                c.notifying = False
            self._sync_connected()
        except dbus.exceptions.DBusException as e:
            log("set-up failed, will retry:", e)
        finally:
            self._registering = False

    def _health(self):
        """The adapter sometimes re-initialises and silently drops our advertisement; put it back."""
        present = self._adapter_present()
        if present:
            self._watch.seen(True)
            self._said_waiting = False
        else:
            self._adapter_missing()
        if not present or not self._ready:
            return True
        self._sync_connected()
        try:
            active = self._adapter_props().Get("org.bluez.LEAdvertisingManager1", "ActiveInstances")
            if int(active) == 0:
                log("advertisement is gone, registering again")
                self._register()
        except dbus.exceptions.DBusException as e:
            log("health check:", e)
        return True

    def _interfaces_added(self, path, interfaces):
        if "org.bluez.Device1" in interfaces:
            self._sync_connected()
        if str(path) == HCI and "org.bluez.GattManager1" in interfaces:
            log("adapter came back, registering again")
            GLib.timeout_add(500, lambda: (self._register() if self._ready else self._try_start()) and False)

    def _bluez_owner(self, name, old, new):
        if new:
            log("bluetoothd restarted, registering again")
            GLib.timeout_add(1500, lambda: (self._register() if self._ready else self._try_start()) and False)

    # ---- phones ----------------------------------------------------------------------------------------------
    def _sync_connected(self):
        now = set()
        try:
            objects = dbus.Interface(self.bus.get_object(BLUEZ, "/"), OM).GetManagedObjects()
            for path, ifaces in objects.items():
                if ifaces.get("org.bluez.Device1", {}).get("Connected"):
                    now.add(peer_of(path))
        except dbus.exceptions.DBusException as e:
            log("listing devices:", e)
        for peer in now - self._connected:
            self._set_connected(peer, True)
        for peer in self._connected - now:
            self._set_connected(peer, False)

    def _device_changed(self, iface, changed, invalidated, path=None):
        # Ask BlueZ who is connected rather than trusting the path: once a phone pairs, BlueZ renames its device
        # from the random address it connected with to its real one, and the disconnect arrives under the new name.
        if "Connected" in changed:
            self._sync_connected()

    def _interfaces_removed(self, path, interfaces):
        if "org.bluez.Device1" in interfaces:
            self._sync_connected()

    def _set_connected(self, peer, connected):
        if connected and peer not in self._connected:
            self._connected.add(peer)
            log("phone connected", peer)
            self.on_connect(peer)
        elif not connected and peer in self._connected:
            self._connected.discard(peer)
            self._deframers.pop(peer, None)
            if not self._connected:
                for c in (self.sta, self.mot, self.rep):
                    c.notifying = False
            log("phone disconnected", peer)
            self.on_disconnect(peer)

    def _written(self, value, device):
        peer = peer_of(device) if device else "unknown"
        if peer not in self._connected and device:
            self._sync_connected()
        message = self._deframers.setdefault(peer, Deframer()).feed(value)
        if message is not None:
            self.on_command(peer, message)
