#!/usr/bin/env python3
"""Throwaway: prove BlueZ 5.53 on the kit can advertise and serve an encrypted GATT service to a phone.
Run on the kit as root:  sudo python3 ble_spike.py"""
import socket
import dbus, dbus.service, dbus.mainloop.glib
from gi.repository import GLib

SVC = "d37e0001-5c4a-4b1e-9f6a-0d5e7e2a5992"
CMD = "d37e0002-5c4a-4b1e-9f6a-0d5e7e2a5992"
STA = "d37e0003-5c4a-4b1e-9f6a-0d5e7e2a5992"
BLUEZ, PROPS, OM = "org.bluez", "org.freedesktop.DBus.Properties", "org.freedesktop.DBus.ObjectManager"
NAME = "Determ-" + socket.gethostname()[-6:]


class Advert(dbus.service.Object):
    PATH = "/determ/adv0"
    def __init__(self, bus): super().__init__(bus, self.PATH)
    @dbus.service.method(PROPS, in_signature="s", out_signature="a{sv}")
    def GetAll(self, iface):
        return {"Type": "peripheral", "ServiceUUIDs": dbus.Array([SVC], signature="s"),
                "LocalName": dbus.String(NAME), "Discoverable": dbus.Boolean(True)}
    @dbus.service.method("org.bluez.LEAdvertisement1")
    def Release(self): print("advert released", flush=True)


class Chrc(dbus.service.Object):
    def __init__(self, bus, path, uuid, flags, service):
        super().__init__(bus, path)
        self.path, self.uuid, self.flags, self.service = path, uuid, flags, service
        self.notifying, self.value = False, b"0"
    def props(self):
        return {"org.bluez.GattCharacteristic1": {"Service": dbus.ObjectPath(self.service), "UUID": self.uuid,
                                                  "Flags": dbus.Array(self.flags, signature="s")}}
    @dbus.service.method("org.bluez.GattCharacteristic1", in_signature="a{sv}", out_signature="ay")
    def ReadValue(self, opts): return dbus.ByteArray(self.value)
    @dbus.service.method("org.bluez.GattCharacteristic1", in_signature="aya{sv}")
    def WriteValue(self, value, opts):
        import time; print("%.3f WRITE" % (time.time() % 1000), bytes(value), "from", opts.get("device"), "mtu", opts.get("mtu"), flush=True)
    @dbus.service.method("org.bluez.GattCharacteristic1")
    def StartNotify(self): self.notifying = True; print("notify on", flush=True)
    @dbus.service.method("org.bluez.GattCharacteristic1")
    def StopNotify(self): self.notifying = False; print("notify off", flush=True)
    @dbus.service.signal(PROPS, signature="sa{sv}as")
    def PropertiesChanged(self, iface, changed, invalidated): pass
    def push(self, data):
        self.value = data
        if self.notifying:
            self.PropertiesChanged("org.bluez.GattCharacteristic1", {"Value": dbus.ByteArray(data)}, [])


class App(dbus.service.Object):
    PATH = "/determ"
    def __init__(self, bus):
        super().__init__(bus, self.PATH)
        self.svc = self.PATH + "/svc0"
        self.cmd = Chrc(bus, self.svc + "/cmd", CMD, ["write-without-response", "encrypt-write"], self.svc)
        self.sta = Chrc(bus, self.svc + "/sta", STA, ["encrypt-read", "notify"], self.svc)
    @dbus.service.method(OM, out_signature="a{oa{sa{sv}}}")
    def GetManagedObjects(self):
        return {dbus.ObjectPath(self.svc): {"org.bluez.GattService1": {"UUID": SVC, "Primary": True}},
                dbus.ObjectPath(self.cmd.path): self.cmd.props(), dbus.ObjectPath(self.sta.path): self.sta.props()}


class Agent(dbus.service.Object):
    PATH = "/determ/agent"
    def __init__(self, bus): super().__init__(bus, self.PATH)
    @dbus.service.method("org.bluez.Agent1", in_signature="os")
    def AuthorizeService(self, dev, uuid): pass
    @dbus.service.method("org.bluez.Agent1", in_signature="o")
    def RequestAuthorization(self, dev): print("pair request", dev, flush=True)
    @dbus.service.method("org.bluez.Agent1", in_signature="ou")
    def RequestConfirmation(self, dev, passkey): print("confirm", dev, flush=True)
    @dbus.service.method("org.bluez.Agent1")
    def Release(self): pass
    @dbus.service.method("org.bluez.Agent1")
    def Cancel(self): pass


def main():
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    hci = "/org/bluez/hci0"
    props = dbus.Interface(bus.get_object(BLUEZ, hci), PROPS)
    props.Set("org.bluez.Adapter1", "Powered", dbus.Boolean(False))     # clears the kernel's stale advertising cache
    import time; time.sleep(1)
    props.Set("org.bluez.Adapter1", "Powered", dbus.Boolean(True)); time.sleep(1)
    props.Set("org.bluez.Adapter1", "Pairable", dbus.Boolean(True))
    agent = Agent(bus)
    am = dbus.Interface(bus.get_object(BLUEZ, "/org/bluez"), "org.bluez.AgentManager1")
    am.RegisterAgent(Agent.PATH, "NoInputNoOutput"); am.RequestDefaultAgent(Agent.PATH)
    app, adv = App(bus), Advert(bus)
    ok = lambda what: (lambda *a: print(what, "registered", flush=True))
    bad = lambda what: (lambda e: print(what, "FAILED:", e, flush=True))
    dbus.Interface(bus.get_object(BLUEZ, hci), "org.bluez.GattManager1").RegisterApplication(
        App.PATH, {}, reply_handler=ok("gatt"), error_handler=bad("gatt"))
    dbus.Interface(bus.get_object(BLUEZ, hci), "org.bluez.LEAdvertisingManager1").RegisterAdvertisement(
        Advert.PATH, {}, reply_handler=ok("advert " + NAME), error_handler=bad("advert"))
    n = [0]
    def tick():
        n[0] += 1; app.sta.push(str(n[0]).encode()); return True
    GLib.timeout_add(1000, tick)
    GLib.MainLoop().run()


if __name__ == "__main__":
    main()
