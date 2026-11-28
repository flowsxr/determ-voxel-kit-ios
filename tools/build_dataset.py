#!/usr/bin/env python3
"""Work out where the camera was for every frame of a recording, and build a splat training set from it.

    python3 tools/build_dataset.py [recordings/rec_XXXX] [--frames 450] [--width 1920]

Replays the recording through the dashboard's depth tracker (depth ICP + gyro), so the camera path comes
from measured geometry and is in metres. Writes into the recording folder:
    poses.npz          camera pose for every tracked frame, plus which way is down (used by find_objects.py)
    ns/images/*.jpg    sharpest tracked stills, lens distortion removed
    ns/transforms.json camera intrinsics and one pose per image (nerfstudio format)
    ns/points.ply      coloured points from the fused depth, used to start the splat on the real surfaces
"""
import argparse
import glob
import json
import os
import struct
import types
import zlib

import cv2
import numpy as np

import voxel_viewer as vv

IMU_TO_DEPTH = np.array([[0, -1, 0], [0.1045, 0, 0.9945], [-0.9945, 0, 0.1045]])   # from the Orbbec SDK


def newest(here):
    return max(glob.glob(os.path.join(here, "recordings", "rec_*")), key=os.path.getmtime, default=None)


def read_rows(rec):
    """frames.csv -> list of (index, time_us, depth_offset, depth_bytes, has_still)."""
    rows = []
    for line in open(os.path.join(rec, "frames.csv")).read().split()[1:]:
        p = list(map(int, line.split(",")))
        rows.append(tuple(p) if len(p) == 5 else (*p, 1))          # early recordings had a still on every frame
    return rows


def depth_image(blob, off, ln):
    """One depth frame at the recorded resolution (uint16 millimetres)."""
    raw = np.frombuffer(zlib.decompress(blob[off:off + ln]), "<u2")
    k = int(round((raw.size / (vv.DW * vv.DH)) ** 0.5))
    return raw.reshape(vv.DH * k, vv.DW * k)


def track(rec, voxel=0.02, log=print):
    """Replay the recording. Returns poses {index: 4x4 depth camera -> world}, sharpness {index}, voxel map, down."""
    rows = read_rows(rec)
    blob = open(os.path.join(rec, "depth.bin"), "rb").read()
    imu = list(struct.iter_unpack("<BQfff", open(os.path.join(rec, "imu.bin"), "rb").read()))
    # IMU times arrive in milliseconds on this camera, frame times in microseconds
    imu_scale = 1000 if imu and imu[len(imu) // 2][1] < rows[len(rows) // 2][1] / 100 else 1
    fusion, tracker, vmap = vv.Fusion(), vv.Tracker(), vv.VoxelMap(voxel)
    fusion.imu_to_depth = E = IMU_TO_DEPTH
    shim = types.SimpleNamespace(view={"zmax": 6.0}, _feat_src=None)
    q_prev, k, poses, sharp, lost, bgr, down = None, 0, {}, {}, 0, None, None
    for n, (idx, ts, off, ln, still) in enumerate(rows):
        while k < len(imu) and imu[k][1] * imu_scale <= ts:
            kind, t, x, y, z = imu[k]
            fusion.on_accel((x, y, z)) if kind == 4 else fusion.on_gyro(t, (x, y, z))
            k += 1
        full = depth_image(blob, off, ln)
        step = full.shape[1] // vv.DW
        mm = full[::step, ::step].astype(np.int64)                 # the tracker works at 320x288
        if still:
            big = cv2.imread(os.path.join(rec, "color", "%06d.jpg" % idx))
            bgr = big if big.shape[:2] == (vv.H, vv.W) else cv2.resize(big, (vv.W, vv.H), interpolation=cv2.INTER_AREA)
        if bgr is None:
            continue
        hint = None
        if fusion.q is not None:
            if q_prev is not None:
                hint = E @ (vv.qrot(q_prev).T @ vv.qrot(fusion.q)) @ E.T
            q_prev = fusion.q
        P, rgb = vv.Viewer._cloud(shim, mm, mm > 0, bgr)
        pin = cv2.remap((mm / 1000.0).astype(np.float32), vv.UND1, vv.UND2, cv2.INTER_NEAREST)
        src = shim._feat_src if still else None                    # colour features only from a fresh still
        if tracker.track(pin, lambda: vv.features(*src) if src else None, hint):
            T = tracker.T.copy()
            poses[idx] = T
            if down is None and fusion.down_cam is not None and n > 30:
                down = T[:3, :3] @ fusion.down_cam                  # gravity direction in world coordinates
            if still:
                sharp[idx] = cv2.Laplacian(cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)[::2, ::2], cv2.CV_64F).var()
            if len(P) and (tracker.new_kf or n % 3 == 0):
                vmap.add(*vv.voxelise(P @ T[:3, :3].T + T[:3, 3], rgb, voxel))
        else:
            lost += 1
        if n % 300 == 0:
            log(f"frame {n}/{len(rows)}  tracked {len(poses)}  lost {lost}  path {tracker.path:.1f} m  mode {tracker.quality.get('mode')}")
    log(f"tracked {len(poses)} of {len(rows)} frames, lost {lost}, walked {tracker.path:.1f} m, {tracker.keyframes} key frames")
    return poses, sharp, vmap, down


def load_or_track(rec, log=print):
    """Poses from <rec>/poses.npz, running the tracker first if they are not there yet."""
    f = os.path.join(rec, "poses.npz")
    if not os.path.exists(f):
        poses, sharp, vmap, down = track(rec, log=log)
        save_poses(rec, poses, sharp, down)
    z = np.load(f)
    return dict(zip(z["ids"].tolist(), z["T"])), dict(zip(z["still_ids"].tolist(), z["sharp"].tolist())), z["down"]


def save_poses(rec, poses, sharp, down):
    ids = np.array(sorted(poses))
    sid = np.array(sorted(sharp))
    np.savez(os.path.join(rec, "poses.npz"), ids=ids, T=np.stack([poses[i] for i in ids]), still_ids=sid,
             sharp=np.array([sharp[i] for i in sid]), down=np.array([0.0, 1.0, 0.0]) if down is None else down)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("rec", nargs="?", help="recording folder (default: newest in ./recordings)")
    ap.add_argument("--frames", type=int, default=450, help="how many stills to keep for training")
    ap.add_argument("--width", type=int, default=1920, help="shrink training images to at most this width")
    ap.add_argument("--voxel", type=float, default=0.02, help="spacing of the starting points, metres")
    a = ap.parse_args()
    rec = a.rec or newest(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if not rec:
        raise SystemExit("no recording found in ./recordings")
    poses, sharp, vmap, down = track(rec, a.voxel, lambda m: print(m, flush=True))
    save_poses(rec, poses, sharp, down)

    out = os.path.join(rec, "ns")
    os.makedirs(os.path.join(out, "images"), exist_ok=True)
    for old in glob.glob(os.path.join(out, "images", "*.jpg")):
        os.remove(old)
    cal = json.load(open(os.path.join(rec, "calib.json")))["color"]
    K, D, size = np.array(cal["K"]), np.array(cal["dist_opencv_k1k2p1p2k3k4k5k6"]), (cal["w"], cal["h"])
    newK, _ = cv2.getOptimalNewCameraMatrix(K, D, size, 0)            # 0: crop so no black border remains
    m1, m2 = cv2.initUndistortRectifyMap(K, D, None, newK, size, cv2.CV_16SC2)
    shrink = min(1.0, a.width / size[0])
    osize = (round(size[0] * shrink), round(size[1] * shrink))
    d2c = np.eye(4)
    d2c[:3, :3], d2c[:3, 3] = vv.R_D2C, vv.T_D2C / 1000.0
    c2d = np.linalg.inv(d2c)
    flip = np.diag([1.0, -1.0, -1.0, 1.0])                            # OpenCV camera axes -> OpenGL (nerfstudio)
    ids = np.array(sorted(i for i in sharp if i in poses))
    frames = []
    for group in np.array_split(ids, min(a.frames, len(ids))):
        best = max(group, key=lambda i: sharp[i])
        name = "%06d.jpg" % best
        img = cv2.remap(cv2.imread(os.path.join(rec, "color", name)), m1, m2, cv2.INTER_LINEAR)
        if shrink < 1:
            img = cv2.resize(img, osize, interpolation=cv2.INTER_AREA)
        cv2.imwrite(os.path.join(out, "images", name), img, [cv2.IMWRITE_JPEG_QUALITY, 95])
        frames.append({"file_path": "images/" + name, "transform_matrix": (poses[best] @ c2d @ flip).tolist()})
    centres, rgb, _ = vmap.solid(2)
    with open(os.path.join(out, "points.ply"), "wb") as f:
        f.write(("ply\nformat binary_little_endian 1.0\nelement vertex %d\nproperty float x\nproperty float y\nproperty float z\n"
                 "property uchar red\nproperty uchar green\nproperty uchar blue\nend_header\n" % len(centres)).encode())
        v = np.zeros(len(centres), [("p", "<f4", 3), ("c", "u1", 3)])
        v["p"], v["c"] = centres, np.clip(rgb, 0, 255)
        f.write(v.tobytes())
    json.dump({"camera_model": "PINHOLE", "w": osize[0], "h": osize[1], "fl_x": newK[0, 0] * shrink, "fl_y": newK[1, 1] * shrink,
               "cx": newK[0, 2] * shrink, "cy": newK[1, 2] * shrink, "ply_file_path": "points.ply", "frames": frames},
              open(os.path.join(out, "transforms.json"), "w"), indent=1)
    s = np.array([sharp[int(f["file_path"][7:13])] for f in frames])
    print(f"wrote {len(frames)} images ({osize[0]}x{osize[1]}) and {len(centres):,} starting points to {out}")
    print(f"sharpness of kept images: median {np.median(s):.0f}, {100 * (s < 80).mean():.0f}% look blurred (below 80)")
