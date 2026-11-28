# Bluetooth spike result, 2026-11-28

Status: the software path is proven from the Mac. Radio reliability and the iPhone check are still open.

## Proven (Mac with bleak as the phone stand-in, antennas fitted)
- Scan finds `Determ-5992e0`, connects, MTU 517.
- Pairing and bonding complete (Just Works), the bond is reused on the next connection.
- Reads return in 0.06 s. Notifications arrive once a second. Writes without response arrive at the service.

## What the kit needs, all found the hard way
1. The advertisement must set `Discoverable: true`, or it carries no Flags field and Apple devices ignore it.
2. Secure Connections must be off (`btmgmt sc off`, MGMT opcode 0x002D value 0). With it on, pairing fails the
   moment the phone sends its public key: the Jetson kernel's `tegra-se-ecdh` crypto driver breaks the key
   exchange. Legacy pairing works.
3. Advertising interval defaults to 1280 ms, which makes discovery slow. Set it to 100 ms with MGMT
   "Set Default System Configuration" (opcode 0x004C), types 0x000a and 0x000b, value 160. This kernel has no
   debugfs knob. Types 0x0017 and 0x0018 are the connection interval (24 and 40), not advertising.
   Python 3.8 cannot bind the management channel through `socket.bind`; use libc `bind` with
   `struct.pack("<HHH", AF_BLUETOOTH, 0xFFFF, 3)`. Working code: `mgmt_try.py`.
4. Write with response does not work. bluetoothd 5.53-0ubuntu3.9 forwards the write, the service replies in
   3 ms (seen with dbus-monitor), and bluetoothd still answers the phone "Unlikely error" after its 5 s
   timeout. Cause not found. Write without response and reads are fine.
5. The adapter sometimes re-initialises ("LE Advertising Manager created" in the bluetoothd log) and silently
   drops the advertisement and GATT registration (`ActiveInstances: 0x00`). The service must watch for this
   and register again.
6. `pkill -f` over SSH kills its own shell when the pattern is in the command line. Use a pid file.
7. `btmgmt` needs a terminal: run it as `script -qfc "btmgmt ..." /dev/null`.

## Radio
- Without antennas: kit heard others at -90 dBm best, Wi-Fi -88/-110 dBm, Mac could not connect.
- With antennas: Wi-Fi -76/-77 dBm (once -83/-110, so one connector may be loose), Mac hears the kit at
  -73 to -79 dBm. One 30 s listen caught 34 of about 300 advertisements, others caught none even with the
  advertisement confirmed active. Not explained yet. Distance between kit and Mac is unknown.

## Not yet done
- iPhone check with nRF Connect (plan Task 1 Step 3), bond surviving a kit reboot.
- Pairing triggered by an encrypted read from a device with no bond (the Mac is already bonded).
