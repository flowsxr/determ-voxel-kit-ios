"""Raw BlueZ management commands this kit needs and BlueZ 5.53's tools cannot send. See kit/spike/RESULT.md.
Python 3.8, standard library (libc bind through ctypes, because socket.bind cannot pick the control channel)."""
import ctypes
import socket
import struct

SET_SECURE_CONNECTIONS = 0x002D
SET_DEFAULT_SYSTEM_CONFIG = 0x004C
LE_MIN_ADV_INTERVAL, LE_MAX_ADV_INTERVAL = 0x000A, 0x000B     # units of 0.625 ms


def packet(opcode: int, index: int, params: bytes) -> bytes:
    return struct.pack("<HHH", opcode, index, len(params)) + params


def set_secure_connections(index: int, on: bool) -> bytes:
    """Off: the Jetson kernel's tegra-se-ecdh driver breaks Secure Connections pairing; legacy pairing works."""
    return packet(SET_SECURE_CONNECTIONS, index, bytes([1 if on else 0]))


def set_advertising_interval(index: int, ms: float) -> bytes:
    units = int(round(ms / 0.625))
    return packet(SET_DEFAULT_SYSTEM_CONFIG, index,
                  struct.pack("<HBH", LE_MIN_ADV_INTERVAL, 2, units) + struct.pack("<HBH", LE_MAX_ADV_INTERVAL, 2, units))


def send(pkt: bytes, timeout: float = 3.0) -> int:
    """Send one command (root only) and return its status byte: 0 is success."""
    opcode = struct.unpack("<H", pkt[:2])[0]
    libc = ctypes.CDLL("libc.so.6", use_errno=True)
    s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI)
    try:
        addr = struct.pack("<HHH", socket.AF_BLUETOOTH, 0xFFFF, 3)          # no device, control channel
        if libc.bind(s.fileno(), addr, len(addr)) != 0:
            raise OSError(ctypes.get_errno(), "cannot open the Bluetooth management channel")
        s.settimeout(timeout)
        s.send(pkt)
        while True:
            d = s.recv(1024)
            event = struct.unpack("<H", d[:2])[0]
            if event in (1, 2) and struct.unpack("<H", d[6:8])[0] == opcode:   # command complete / command status
                return d[8]
    finally:
        s.close()
