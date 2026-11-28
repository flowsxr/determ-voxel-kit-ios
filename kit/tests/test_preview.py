import io
import threading
import time
import urllib.error
import urllib.request

import pytest

from kit.agent.preview import parse_multipart, serve


@pytest.fixture
def server():
    box = {"jpeg": None}
    srv = serve(0, lambda: box["jpeg"], host="127.0.0.1", interval=0.02)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield box, "http://127.0.0.1:%d" % srv.server_address[1]
    srv.shutdown()


def test_jpg_503_when_empty(server):
    box, url = server
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(url + "/preview.jpg", timeout=3)
    assert e.value.code == 503


def test_jpg_returns_latest_with_cors_header(server):
    box, url = server
    box["jpeg"] = b"\xff\xd8one"
    r = urllib.request.urlopen(url + "/preview.jpg", timeout=3)
    assert r.read() == b"\xff\xd8one"
    assert r.headers["Access-Control-Allow-Origin"] == "*" and r.headers["Content-Type"] == "image/jpeg"
    assert r.headers["Cache-Control"] == "no-store"


def test_unknown_path_is_404(server):
    box, url = server
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(url + "/etc/passwd", timeout=3)
    assert e.value.code == 404


def test_mjpg_emits_two_parts(server):
    box, url = server
    box["jpeg"] = b"\xff\xd8one"
    r = urllib.request.urlopen(url + "/preview.mjpg", timeout=3)
    assert r.headers["Content-Type"].startswith("multipart/x-mixed-replace; boundary=")
    parts = parse_multipart(r)
    assert next(parts) == b"\xff\xd8one"
    box["jpeg"] = b"\xff\xd8two"
    assert next(parts) == b"\xff\xd8two"
    r.close()


def test_parse_multipart_reads_gstreamer_output():
    raw = (b"--determ\r\nContent-Type: image/jpeg\r\nContent-Length: 5\r\n\r\nAAAAA\r\n"
           b"--determ\r\nContent-Type: image/jpeg\r\nContent-Length: 4\r\n\r\nB\r\nB\r\n")
    assert list(parse_multipart(io.BytesIO(raw))) == [b"AAAAA", b"B\r\nB"]


def test_parse_multipart_stops_on_truncated_stream():
    raw = b"--determ\r\nContent-Type: image/jpeg\r\nContent-Length: 50\r\n\r\nshort"
    assert list(parse_multipart(io.BytesIO(raw))) == []


def test_depth_stream_is_served_beside_the_colour_one():
    box = {"colour": b"\xff\xd8c", "depth": None}
    srv = serve(0, lambda: box["colour"], host="127.0.0.1", interval=0.02, depth=lambda: box["depth"])
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = "http://127.0.0.1:%d" % srv.server_address[1]
    try:
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(url + "/depth.jpg", timeout=3)
        assert e.value.code == 503
        box["depth"] = b"\xff\xd8d"
        assert urllib.request.urlopen(url + "/depth.jpg", timeout=3).read() == b"\xff\xd8d"
        r = urllib.request.urlopen(url + "/depth.mjpg", timeout=3)
        assert next(parse_multipart(r)) == b"\xff\xd8d"
        r.close()
        assert urllib.request.urlopen(url + "/preview.jpg", timeout=3).read() == b"\xff\xd8c"
    finally:
        srv.shutdown()


def test_depth_pipeline_takes_raw_rgb_of_the_size_the_capture_sends():
    from kit.agent.preview import DEPTH_GST, DEPTH_WH
    assert DEPTH_WH == (160, 144)
    assert "rawvideoparse" in DEPTH_GST and "width=160" in DEPTH_GST and "height=144" in DEPTH_GST and "format=rgb" in DEPTH_GST


@pytest.fixture
def playback(tmp_path):
    rec = tmp_path / "rec_20261128_000000" / "color"
    rec.mkdir(parents=True)
    for i, body in ((6, b"CCC"), (0, b"A"), (3, b"BB")):              # written out of order on purpose
        (rec / ("%06d.jpg" % i)).write_bytes(body)
    (tmp_path / "secret.txt").write_text("no")
    # "cat" stands in for GStreamer: what comes out is exactly what was fed in, in the order it was fed
    srv = serve(0, lambda: None, host="127.0.0.1", rec_root=str(tmp_path), play_argv=["cat"], play_interval=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield "http://127.0.0.1:%d" % srv.server_address[1]
    srv.shutdown()


def test_recording_plays_back_its_stills_in_frame_order(playback):
    r = urllib.request.urlopen(playback + "/rec/rec_20261128_000000/play.mjpg", timeout=5)
    assert r.headers["Content-Type"].startswith("multipart/x-mixed-replace; boundary=")
    assert r.headers["Access-Control-Allow-Origin"] == "*"
    assert r.read() == b"ABBCCC"


def test_a_built_mesh_and_its_facts_are_served(playback, tmp_path):
    import json
    folder = tmp_path / "rec_20261128_000000" / "mesh"
    folder.mkdir()
    (folder / "mesh.bin").write_bytes(b"DMS1" + bytes(range(200)))
    (folder / "info.json").write_text(json.dumps({"triangles": 12}))
    r = urllib.request.urlopen(playback + "/rec/rec_20261128_000000/mesh.bin", timeout=5)
    assert r.headers["Content-Type"] == "application/octet-stream" and r.headers["Content-Length"] == "204"
    assert r.headers["Access-Control-Allow-Origin"] == "*"
    assert r.read() == b"DMS1" + bytes(range(200))
    assert json.loads(urllib.request.urlopen(playback + "/rec/rec_20261128_000000/mesh.json", timeout=5).read()) == {"triangles": 12}
    with pytest.raises(urllib.error.HTTPError) as e:                  # built without a photo texture: no model file
        urllib.request.urlopen(playback + "/rec/rec_20261128_000000/model.glb", timeout=5)
    assert e.value.code == 404
    (folder / "model.glb").write_bytes(b"glTF" + bytes(range(96)))
    r = urllib.request.urlopen(playback + "/rec/rec_20261128_000000/model.glb", timeout=5)
    assert r.headers["Content-Type"] == "model/gltf-binary" and r.headers["Access-Control-Allow-Origin"] == "*"
    assert r.read() == b"glTF" + bytes(range(96))


def test_a_recording_without_a_mesh_says_so(playback):
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(playback + "/rec/rec_20261128_000000/mesh.bin", timeout=5)
    assert e.value.code == 404


def test_playback_can_start_part_way_through(playback):
    r = urllib.request.urlopen(playback + "/rec/rec_20261128_000000/play.mjpg?from=1", timeout=5)
    assert r.read() == b"BBCCC"


def test_playback_can_show_a_single_picture(playback):
    r = urllib.request.urlopen(playback + "/rec/rec_20261128_000000/play.mjpg?from=1&count=1", timeout=5)
    assert r.read() == b"BB"


@pytest.mark.parametrize("query", ["from=99", "from=-4", "from=abc", "count=0", "from=1&count=abc"])
def test_playback_copes_with_a_bad_position(playback, query):
    body = urllib.request.urlopen(playback + "/rec/rec_20261128_000000/play.mjpg?" + query, timeout=5).read()
    assert body in (b"", b"ABBCCC", b"BBCCC", b"CCC")


def test_recording_info_gives_the_number_of_pictures_and_their_rate(playback):
    import json
    r = urllib.request.urlopen(playback + "/rec/rec_20261128_000000/info.json", timeout=5)
    assert r.headers["Access-Control-Allow-Origin"] == "*"
    assert json.loads(r.read()) == {"stills": 3, "rate": 10}


@pytest.mark.parametrize("path", ["/rec/rec_20261128_999999/play.mjpg", "/rec/../secret.txt", "/rec/%2e%2e/secret.txt",
                                  "/rec/rec_20261128_000000/color/000000.jpg", "/rec/notarecording/play.mjpg", "/rec/"])
def test_playback_serves_nothing_but_known_recordings(playback, path):
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(playback + path, timeout=3)
    assert e.value.code == 404


def test_pair_and_calibration_for_the_3d_view():
    import json as _json, struct as _struct
    box = {"pair": None, "calib": None}
    srv = serve(0, lambda: None, host="127.0.0.1", pair=lambda: box["pair"], calib=lambda: box["calib"])
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = "http://127.0.0.1:%d" % srv.server_address[1]
    try:
        for path in ("/pair.bin", "/calib.json"):
            with pytest.raises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(url + path, timeout=3)
            assert e.value.code == 503
        box["calib"] = {"depth": {"w": 640}}
        box["pair"] = (2, 1, b"\x01\x00\x02\x00", b"\xff\xd8jpg")
        r = urllib.request.urlopen(url + "/calib.json", timeout=3)
        assert _json.loads(r.read()) == {"depth": {"w": 640}} and r.headers["Access-Control-Allow-Origin"] == "*"
        r = urllib.request.urlopen(url + "/pair.bin", timeout=3)
        body = r.read()
        assert r.headers["Access-Control-Allow-Origin"] == "*" and r.headers["Content-Type"] == "application/octet-stream"
        assert body[:4] == b"DPC1"
        w, h, jpeg_len = _struct.unpack("<HHI", body[4:12])
        assert (w, h, jpeg_len) == (2, 1, 5)
        assert body[12:16] == b"\x01\x00\x02\x00" and body[16:] == b"\xff\xd8jpg"
    finally:
        srv.shutdown()


def test_replay_keeps_to_the_clock_however_long_each_picture_takes_to_send():
    """The phone's seek bar moves by the clock. If the kit paused a full tenth of a second after each picture on top
    of the time to read and shrink it, the bar would run ahead of what is on screen."""
    from kit.agent.preview import pause_before_next
    assert pause_before_next(sent=1, interval=0.1, started=100.0, now=100.03) == pytest.approx(0.07)
    assert pause_before_next(sent=10, interval=0.1, started=100.0, now=100.95) == pytest.approx(0.05)
    assert pause_before_next(sent=3, interval=0.1, started=100.0, now=100.5) == 0, "running late: no pause, catch up"
