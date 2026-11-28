"""Wire format shared with the phone app: framing, commands, replies, motion. Python 3.8, standard library."""
import json
import struct
from typing import List, NamedTuple, Optional

CHUNK = 180
MAX_COMMAND = 500
COMMANDS = ("wifi_scan", "wifi_join", "record_start", "record_stop", "recordings", "delete", "identify", "exposure", "mesh_build", "mesh_cancel")


class ProtocolError(Exception):
    pass


class Command(NamedTuple):
    id: int
    cmd: str
    args: dict


def frame(payload: bytes, chunk: int = CHUNK) -> List[bytes]:
    """Split a message into Bluetooth values: one header byte (1 on the last chunk, else 0) then the data."""
    parts = [payload[i:i + chunk] for i in range(0, len(payload), chunk)] or [b""]
    return [bytes([1 if i == len(parts) - 1 else 0]) + p for i, p in enumerate(parts)]


class Deframer:
    def __init__(self):
        self._buf = bytearray()

    def feed(self, chunk: bytes) -> Optional[bytes]:
        if not chunk:
            return None
        self._buf += chunk[1:]
        if chunk[0] != 1:
            return None
        out, self._buf = bytes(self._buf), bytearray()
        return out


def parse_command(raw: bytes) -> Command:
    if len(raw) > MAX_COMMAND:
        raise ProtocolError("command too long")
    try:
        msg = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ProtocolError("command is not JSON")
    if not isinstance(msg, dict):
        raise ProtocolError("command must be an object")
    cid, cmd = msg.get("id"), msg.get("cmd")
    if isinstance(cid, bool) or not isinstance(cid, int):
        raise ProtocolError("command needs a whole-number id")
    if cmd not in COMMANDS:
        raise ProtocolError("unknown command")
    return Command(cid, cmd, {k: v for k, v in msg.items() if k not in ("id", "cmd")})


def reply_ok(id: int, **result) -> bytes:
    return json.dumps(dict({"id": id, "ok": True}, **result), separators=(",", ":")).encode()


def reply_error(id: int, error: str) -> bytes:
    return json.dumps({"id": id, "ok": False, "error": error}, separators=(",", ":")).encode()


def pack_motion(w: float, x: float, y: float, z: float) -> bytes:
    return struct.pack("<4f", w, x, y, z)
