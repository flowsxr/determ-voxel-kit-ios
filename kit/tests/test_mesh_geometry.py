"""The numpy-only parts of the on-kit mesh builder, checked against OpenCV where OpenCV does the same job."""
import json
import os
import struct

import numpy as np
import pytest

from kit.agent.mesh import geometry as g

cv2 = pytest.importorskip("cv2")
CAL = json.load(open(os.path.join(os.path.dirname(__file__), "calib_sample.json")))


def test_undistort_map_matches_opencv():
    d = CAL["depth"]
    K, D = np.array(d["K"]), np.array(d["dist_opencv_k1k2p1p2k3k4k5k6"])
    mx, my = g.undistort_map(K, D, d["w"], d["h"])
    cx, cy = cv2.initUndistortRectifyMap(K, D, None, K, (d["w"], d["h"]), cv2.CV_32FC1)
    assert mx.shape == (d["h"], d["w"])
    assert np.abs(mx - cx).max() < 0.01 and np.abs(my - cy).max() < 0.01


def test_remap_nearest_takes_the_nearest_pixel_and_zero_outside():
    img = np.arange(12, dtype=np.uint16).reshape(3, 4)
    mx = np.array([[0.4, 2.6], [-1.0, 3.0]], np.float32)
    my = np.array([[0.0, 1.4], [0.0, 2.6]], np.float32)
    assert g.remap_nearest(img, mx, my).tolist() == [[0, 7], [0, 0]]


def test_clean_depth_drops_near_far_and_the_pixels_beside_a_depth_jump():
    d = np.full((7, 9), 1000.0, np.float32)
    d[:, 5:] = 2000.0                       # a step edge between column 4 and 5
    d[0, 0], d[6, 0] = 100.0, 9000.0        # too near, too far
    out = g.clean_depth(d, zmax=4.5)
    assert out[3, 1] == pytest.approx(1.0) and out[3, 8] == pytest.approx(2.0)
    assert (out[:, 3:7] == 0).all(), "the edge and its neighbours are removed (flying pixels sit there)"
    assert out[0, 0] == 0 and out[6, 0] == 0


def test_colour_pixels_match_opencv_projection():
    reg = g.ColourRegistration(CAL, scale=0.25)
    pts = np.array([[0.0, 0.0, 1.0], [0.4, -0.2, 2.0], [-0.7, 0.3, 1.5]])
    c, x = CAL["color"], CAL["depth_to_color"]
    K = np.array(c["K"]) * 0.25
    K[2, 2] = 1
    # The camera's own depth-to-colour matrix is used exactly as the SDK reports it, as the Mac tools do. (Its first
    # row is 0.5% short of unit length, so it is not handed to OpenCV as a rotation, which would quietly "repair" it.)
    moved = pts @ np.array(x["R"]).T + np.array(x["T_mm"]) / 1000.0
    want, _ = cv2.projectPoints(moved, np.zeros(3), np.zeros(3), K, np.array(c["dist_opencv_k1k2p1p2k3k4k5k6"]))
    u, v, ok = reg.pixels(pts)
    assert ok.all()
    assert np.abs(np.stack([u, v], 1) - want.reshape(-1, 2)).max() < 0.05


def test_colours_are_sampled_from_the_picture_and_grey_where_the_colour_camera_cannot_see():
    reg = g.ColourRegistration(CAL, scale=0.25)
    picture = np.zeros((540, 960, 3), np.uint8)
    picture[:, :, 0] = 200
    depth = np.zeros((576, 640), np.float32)
    depth[288, 320], depth[570, 320] = 1.0, 1.0        # centre is seen by both cameras; the bottom edge of depth is not
    out = reg.colours(depth, picture)
    assert out.shape == (576, 640, 3) and out[288, 320].tolist() == [200, 0, 0]
    assert out[570, 320].tolist() == [128, 128, 128]


def test_rows_reads_frames_csv(tmp_path):
    (tmp_path / "frames.csv").write_text("index,time_us,depth_offset,depth_bytes,has_color\n0,100,0,10,0\n1,133,10,12,1\n")
    assert g.rows(str(tmp_path)) == [(0, 100, 0, 10, 0), (1, 133, 10, 12, 1)]


def test_mesh_file_layout(tmp_path):
    v = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]], np.float32)
    c = np.array([[255, 0, 0], [0, 255, 0], [0, 0, 255], [9, 9, 9]], np.uint8)
    t = np.array([[0, 1, 2], [0, 2, 3]], np.uint32)
    f = tmp_path / "mesh.bin"
    g.write_mesh(str(f), v, c, t)
    b = f.read_bytes()
    assert b[:4] == b"DMS1" and struct.unpack("<II", b[4:12]) == (4, 2)
    assert np.frombuffer(b, "<f4", 12, 12).reshape(4, 3).tolist() == v.tolist()
    assert np.frombuffer(b, np.uint8, 16, 12 + 48).reshape(4, 4)[:, :3].tolist() == c.tolist()      # rgb + one pad byte
    assert np.frombuffer(b, "<u4", 6, 12 + 48 + 16).tolist() == [0, 1, 2, 0, 2, 3]
    assert len(b) == 12 + 48 + 16 + 24


def test_upright_turns_measured_up_onto_plus_y_and_centres_the_floor_plan():
    up = np.array([0.0, -0.8, 0.6])                     # "up" as the first camera saw it
    v = np.array([[1.0, 2.0, 3.0], [3.0, 2.0, 5.0]], np.float32)
    out, R = g.upright(v, up)
    assert np.allclose(R @ up, [0, 1, 0], atol=1e-6) and np.allclose(R @ R.T, np.eye(3), atol=1e-6)
    assert abs(out[:, 0].mean()) < 1e-5 and abs(out[:, 2].mean()) < 1e-5
    assert out[:, 1].min() == pytest.approx(0, abs=1e-5), "the lowest point sits on the ground plane"


def _pose(x=0.0, turn_deg=0.0):
    a = np.radians(turn_deg)
    T = np.eye(4)
    T[:3, :3] = [[np.cos(a), 0, np.sin(a)], [0, 1, 0], [-np.sin(a), 0, np.cos(a)]]
    T[0, 3] = x
    return T


def test_frames_to_fuse_skips_those_where_the_camera_barely_moved():
    """Holding the kit still for ten seconds should not cost ten seconds of fusing a hundred identical frames."""
    poses = {0: _pose(), 1: _pose(0.004), 2: _pose(0.008), 3: _pose(0.03), 4: _pose(0.031), 5: _pose(0.031, 2.0), 6: _pose(0.032, 2.2)}
    assert g.frames_to_fuse(poses, [0, 1, 2, 3, 4, 5, 6], move=0.025, turn_deg=1.5, every=100) == [0, 3, 5]


def test_frames_to_fuse_still_takes_one_now_and_then_when_nothing_moves():
    poses = {i: _pose() for i in range(12)}
    assert g.frames_to_fuse(poses, list(range(12)), every=5) == [0, 5, 10]


def test_voxel_is_finer_for_something_small_than_for_a_big_room():
    assert g.voxel_for(0.5) == 0.01 and g.voxel_for(4.0) == 0.01
    assert g.voxel_for(4.1) == 0.015 and g.voxel_for(40) == 0.015


def test_rows_skips_a_half_written_last_line(tmp_path):
    (tmp_path / "frames.csv").write_text("index,time_us,depth_offset,depth_bytes,has_color\n0,100,0,10,0\n1,133,10,12,1\n2,166,2")
    assert g.rows(str(tmp_path)) == [(0, 100, 0, 10, 0), (1, 133, 10, 12, 1)]


def test_rigid_removes_stretch_and_skew_from_a_pose_but_keeps_where_it_points():
    """Poses are chained hundreds of times; without this, rounding in each step slowly stretches the whole model."""
    a = np.radians(30)
    true = np.array([[np.cos(a), -np.sin(a), 0], [np.sin(a), np.cos(a), 0], [0, 0, 1]])
    T = np.eye(4)
    T[:3, :3] = true @ np.diag([1.01, 0.99, 1.0]) + 0.004
    T[:3, 3] = [1, 2, 3]
    out = g.rigid(T)
    R = out[:3, :3]
    assert np.allclose(R @ R.T, np.eye(3), atol=1e-9) and np.linalg.det(R) == pytest.approx(1)
    assert np.degrees(np.arccos((np.trace(true.T @ R) - 1) / 2)) < 1.0
    assert out[:3, 3].tolist() == [1, 2, 3] and out[3].tolist() == [0, 0, 0, 1]
