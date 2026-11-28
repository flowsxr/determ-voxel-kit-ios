#!/usr/bin/env python3
"""Throwaway: send raw BlueZ management commands (run as root).  mgmt_try.py advint 160 | sc 0"""
import ctypes, socket, struct, sys
libc = ctypes.CDLL("libc.so.6", use_errno=True)
def mgmt(opcode, index, params):
    s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI)
    addr = struct.pack("<HHH", socket.AF_BLUETOOTH, 0xFFFF, 3)      # HCI_DEV_NONE, HCI_CHANNEL_CONTROL
    if libc.bind(s.fileno(), addr, len(addr)) != 0:
        raise OSError(ctypes.get_errno(), "bind")
    s.send(struct.pack("<HHH", opcode, index, len(params)) + params)
    s.settimeout(3)
    while True:
        d = s.recv(1024)
        ev, idx, ln = struct.unpack("<HHH", d[:6])
        if ev in (1, 2) and struct.unpack("<H", d[6:8])[0] == opcode:      # command complete / status
            return d[8], d[9:]
if sys.argv[1] == "set":            # set <type hex> <value> [<type hex> <value> ...]
    body = b"".join(struct.pack("<HBH", int(t, 16), 2, int(v)) for t, v in zip(sys.argv[2::2], sys.argv[3::2]))
    st, _ = mgmt(0x004C, 0, body)
    print("set", sys.argv[2:], "-> status", st)
elif sys.argv[1] == "sc":
    st, _ = mgmt(0x002D, 0, bytes([int(sys.argv[2])]))
    print("secure connections", sys.argv[2], "-> status", st)
elif sys.argv[1] == "readcfg":
    st, body = mgmt(0x004B, 0, b"")
    print("status", st); i = 0
    while i < len(body):
        t, l = struct.unpack("<HB", body[i:i+3]); print(hex(t), int.from_bytes(body[i+3:i+3+l], "little")); i += 3 + l
