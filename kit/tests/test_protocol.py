import json
import os

import pytest

from kit.agent.protocol import (Command, Deframer, ProtocolError, frame, pack_motion, parse_command,
                                reply_error, reply_ok)

VECTORS = os.path.join(os.path.dirname(__file__), "vectors.json")


def test_frame_short():
    assert frame(b"{}") == [b"\x01{}"]


def test_frame_long():
    frames = frame(b"a" * 400)
    assert [f[0] for f in frames] == [0, 0, 1]
    assert [len(f) for f in frames] == [181, 181, 41]


def test_empty_payload():
    assert frame(b"") == [b"\x01"]


def test_roundtrip():
    p = bytes(range(256)) + b"x" * 144
    d = Deframer()
    assert [d.feed(f) for f in frame(p)] == [None, None, p]


def test_deframer_resets_after_message():
    d = Deframer()
    assert d.feed(b"\x01one") == b"one"
    assert d.feed(b"\x00tw") is None
    assert d.feed(b"\x01o") == b"two"


def test_deframer_ignores_empty_chunk():
    d = Deframer()
    assert d.feed(b"") is None
    assert d.feed(b"\x01ok") == b"ok"


def test_parse_command_ok():
    c = parse_command(b'{"id":7,"cmd":"wifi_join","ssid":"a","password":"b"}')
    assert c == Command(7, "wifi_join", {"ssid": "a", "password": "b"})


@pytest.mark.parametrize("raw", [
    b"not json",
    b'{"cmd":"identify"}',
    b'{"id":"7","cmd":"identify"}',
    b'{"id":true,"cmd":"identify"}',
    b'{"id":1,"cmd":"format_disk"}',
    b'[1,2]',
    b"\xff\xfe",
    b'{"id":1,"cmd":"identify","pad":"' + b"x" * 500 + b'"}',
])
def test_parse_rejects(raw):
    with pytest.raises(ProtocolError):
        parse_command(raw)


def test_replies():
    assert json.loads(reply_ok(3, name="k")) == {"id": 3, "ok": True, "name": "k"}
    assert json.loads(reply_error(4, "no")) == {"id": 4, "ok": False, "error": "no"}


def test_pack_motion():
    assert pack_motion(1, 0, 0, 0) == bytes.fromhex("0000803f000000000000000000000000")


def test_vectors_file_matches():
    v = json.load(open(VECTORS))
    assert len(v["frames"]) >= 3
    for entry in v["frames"]:
        payload = entry["payload_utf8"].encode()
        frames = [bytes.fromhex(h) for h in entry["frames_hex"]]
        assert frame(payload) == frames
        d = Deframer()
        assert [d.feed(f) for f in frames][-1] == payload
    assert pack_motion(*v["motion"]["wxyz"]) == bytes.fromhex(v["motion"]["hex"])
