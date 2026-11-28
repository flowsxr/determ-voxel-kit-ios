"""The whole mesh build, on a small made-up recording: a camera sliding sideways past the corner of a room."""
import json
import os
import struct
import zlib

import numpy as np
import pytest

pytest.importorskip("open3d")
Image = pytest.importorskip("PIL.Image")

from kit.agent.mesh import build as b           # noqa: E402

W, H, F = 640, 576, 505.0
CAL = {"color": {"w": 3840, "h": 2160, "K": [[2240.0, 0, 1920.0], [0, 2240.0, 1080.0], [0, 0, 1]],
                 "dist_opencv_k1k2p1p2k3k4k5k6": [0.0] * 8},
       "depth": {"w": W, "h": H, "K": [[F, 0, 320.0], [0, F, 288.0], [0, 0, 1]], "dist_opencv_k1k2p1p2k3k4k5k6": [0.0] * 8},
       "depth_to_color": {"R": [[1, 0, 0], [0, 1, 0], [0, 0, 1]], "T_mm": [-32.0, 0.0, 0.0]},
       "imu_to_depth": [[0, -1, 0], [0, 0, 1], [-1, 0, 0]]}


def depth_of_room(cam_x):
    """What a depth camera at (cam_x, 0, 0) looking along +z sees: a back wall, a side wall, a floor and a box."""
    u, v = np.meshgrid(np.arange(W), np.arange(H))
    dx, dy = (u - 320.0) / F, (v - 288.0) / F                      # ray direction (dx, dy, 1)
    z = np.full((H, W), 2.5)                                        # back wall at z = 2.5
    with np.errstate(divide="ignore", invalid="ignore"):
        side = (1.2 - cam_x) / dx                                   # side wall at x = 1.2
        floor = 0.9 / dy                                            # floor 0.9 m below the camera (y is down)
    z = np.where((dx > 0) & (side > 0) & (side < z), side, z)
    z = np.where((dy > 0) & (floor > 0) & (floor < z), floor, z)
    x, y = cam_x + dx * 1.6, dy * 1.6                               # a box face at z = 1.6
    z = np.where((np.abs(x + 0.2) < 0.25) & (y > 0.3) & (y < 0.9) & (z > 1.6), 1.6, z)
    return (z * 1000).astype("<u2")


def make_recording(folder, frames=36, step=0.02):
    os.makedirs(os.path.join(folder, "color"))
    json.dump(CAL, open(os.path.join(folder, "calib.json"), "w"))
    picture = Image.new("RGB", (3840, 2160), (40, 160, 220))
    rows, blob, imu = ["index,time_us,depth_offset,depth_bytes,has_color"], b"", b""
    for i in range(frames):
        z = zlib.compress(depth_of_room(i * step).tobytes(), 1)
        rows.append("%d,%d,%d,%d,1" % (i, 1_000_000 + i * 100_000, len(blob), len(z)))
        blob += z
        picture.save(os.path.join(folder, "color", "%06d.jpg" % i), quality=60)
        for k in range(10):                                         # at rest: gravity along the sensor's z, no turning
            t = 1_000_000 + i * 100_000 + k * 10_000
            imu += struct.pack("<BQfff", 4, t, 0.0, 0.0, 9.81) + struct.pack("<BQfff", 5, t, 0.0, 0.0, 0.0)
    open(os.path.join(folder, "frames.csv"), "w").write("\n".join(rows) + "\n")
    open(os.path.join(folder, "depth.bin"), "wb").write(blob)
    open(os.path.join(folder, "imu.bin"), "wb").write(imu)
    return folder


@pytest.fixture(scope="module")
def recording(tmp_path_factory):
    return make_recording(str(tmp_path_factory.mktemp("rec") / "rec_20261128_000000"))


def test_builds_a_coloured_model_and_follows_the_camera(recording):
    info = b.build(recording)
    assert os.path.getsize(os.path.join(recording, "mesh", "mesh.bin")) == info["bytes"] > 100_000
    assert info["triangles"] > 5_000 and info["left_out"] == 0
    assert info["path_m"] == pytest.approx(0.70, abs=0.08), "the camera slid 35 steps of 2 cm"
    raw = open(os.path.join(recording, "mesh", "mesh.bin"), "rb").read()
    nv = struct.unpack("<I", raw[4:8])[0]
    colours = np.frombuffer(raw, np.uint8, nv * 4, 12 + nv * 12).reshape(nv, 4)[:, :3]
    seen = colours[(colours != 128).any(1)]
    assert len(seen) > nv // 3 and np.abs(np.median(seen, 0) - [40, 160, 220]).max() < 12, "painted from the stills"
    v = np.frombuffer(raw, "<f4", nv * 3, 12).reshape(nv, 3)
    assert v[:, 1].min() == pytest.approx(0, abs=1e-4) and 0.8 < v[:, 1].max() < 2.6, "upright, standing on the floor"


def test_a_recording_cut_short_by_a_power_cut_still_builds(recording, tmp_path):
    """The last line of frames.csv half written, depth.bin ending mid-frame, imu.bin ending mid-sample."""
    import shutil
    cut = str(tmp_path / "rec_20261128_000001")
    shutil.copytree(recording, cut, ignore=shutil.ignore_patterns("mesh"))
    lines = open(os.path.join(cut, "frames.csv")).read().split("\n")
    open(os.path.join(cut, "frames.csv"), "w").write("\n".join(lines[:-3]) + "\n" + lines[-3][:9])
    size = os.path.getsize(os.path.join(cut, "depth.bin"))
    os.truncate(os.path.join(cut, "depth.bin"), size - 5000)
    os.truncate(os.path.join(cut, "imu.bin"), os.path.getsize(os.path.join(cut, "imu.bin")) - 7)
    info = b.build(cut)
    assert info["triangles"] > 5_000 and 30 <= info["frames"] <= 35


def test_frames_the_camera_could_not_place_are_left_out_not_guessed(recording, tmp_path):
    """Blank depth (the lens covered) must not be fused where the gyroscope guesses the camera was."""
    import shutil
    bad = str(tmp_path / "rec_20261128_000002")
    shutil.copytree(recording, bad, ignore=shutil.ignore_patterns("mesh"))
    rows = open(os.path.join(bad, "frames.csv")).read().split("\n")
    blob = bytearray(open(os.path.join(bad, "depth.bin"), "rb").read())
    blank = zlib.compress(np.zeros((H, W), "<u2").tobytes(), 1)
    for n in range(20, 26):                                         # six frames in the middle see nothing
        i, t, off, ln, c = rows[1 + n].split(",")
        rows[1 + n] = "%s,%s,%d,%d,%s" % (i, t, len(blob), len(blank), c)
        blob += blank
    open(os.path.join(bad, "frames.csv"), "w").write("\n".join(rows))
    open(os.path.join(bad, "depth.bin"), "wb").write(bytes(blob))
    info = b.build(bad)
    assert info["frames"] == 30 and info["triangles"] > 5_000


def test_a_recording_where_the_camera_was_mostly_lost_is_refused_in_plain_words(recording, tmp_path):
    import shutil
    bad = str(tmp_path / "rec_20261128_000003")
    shutil.copytree(recording, bad, ignore=shutil.ignore_patterns("mesh"))
    rows = open(os.path.join(bad, "frames.csv")).read().split("\n")
    blob = bytearray(open(os.path.join(bad, "depth.bin"), "rb").read())
    blank = zlib.compress(np.zeros((H, W), "<u2").tobytes(), 1)
    for n in range(8, 36):
        i, t, off, ln, c = rows[1 + n].split(",")
        rows[1 + n] = "%s,%s,%d,%d,%s" % (i, t, len(blob), len(blank), c)
        blob += blank
    open(os.path.join(bad, "frames.csv"), "w").write("\n".join(rows))
    open(os.path.join(bad, "depth.bin"), "wb").write(bytes(blob))
    with pytest.raises(b.BuildError, match="could not follow the camera for most of this recording"):
        b.build(bad)
    assert not os.path.exists(os.path.join(bad, "mesh", "mesh.bin"))
