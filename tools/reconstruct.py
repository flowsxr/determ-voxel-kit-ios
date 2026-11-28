#!/usr/bin/env python3
"""Fuse every depth frame of a recording into one precise surface (TSDF fusion), tightening the camera path on the way.

    .venv/bin/python tools/reconstruct.py [recordings/rec_XXXX] [--voxel 0.008] [--passes 2]

This is what a depth camera is good at: thousands of millimetre-accurate depth images averaged into one
surface. Steps:
  1. start from the tracker's camera path (poses.npz, from build_dataset.py)
  2. fuse a coarse model, then re-align every frame against that model (frame-to-model ICP); repeat.
     This removes most of the drift the live tracker leaves behind.
  3. fuse all frames at full depth resolution into a fine model and extract the mesh.
Writes <recording>/recon/: poses.npz (refined), mesh.ply (full detail, world coordinates).
Then: .venv/bin/python tools/texture_mesh.py   to paint it from the colour stills.
"""
import argparse
import glob
import json
import os
import time
import zlib

import cv2
import numpy as np
import open3d as o3d

T0 = time.time()


def log(msg):
    print(f"[{time.time() - T0:6.1f}s] {msg}", flush=True)


class Recording:
    """Depth frames of a recording as undistorted (pinhole) metric images."""

    def __init__(self, rec):
        self.rec = rec
        cal = json.load(open(os.path.join(rec, "calib.json")))
        self.cal = cal
        d = cal["depth"]
        self.w, self.h, self.K = d["w"], d["h"], np.array(d["K"])
        D = np.array(d["dist_opencv_k1k2p1p2k3k4k5k6"])
        self.m1, self.m2 = cv2.initUndistortRectifyMap(self.K, D, None, self.K, (self.w, self.h), cv2.CV_32FC1)
        self.rows = []
        for line in open(os.path.join(rec, "frames.csv")).read().split()[1:]:
            p = list(map(int, line.split(",")))
            self.rows.append(p if len(p) == 5 else p + [1])
        self.blob = open(os.path.join(rec, "depth.bin"), "rb").read()
        self.by_index = {r[0]: r for r in self.rows}
        self.intr = o3d.camera.PinholeCameraIntrinsic(self.w, self.h, self.K[0, 0], self.K[1, 1], self.K[0, 2], self.K[1, 2])
        u, v = np.meshgrid(np.arange(self.w), np.arange(self.h))
        self.xg, self.yg = (u - self.K[0, 2]) / self.K[0, 0], (v - self.K[1, 2]) / self.K[1, 1]

    def depth(self, idx, zmax=4.5):
        """Pinhole depth in metres (float32), 0 = no reading. Depth edges and far readings are removed."""
        _, _, off, ln, _ = self.by_index[idx]
        d = np.frombuffer(zlib.decompress(self.blob[off:off + ln]), "<u2").reshape(self.h, self.w).astype(np.float32)
        d = cv2.remap(d, self.m1, self.m2, cv2.INTER_NEAREST)
        jump = np.zeros_like(d)
        dx, dy = np.abs(d[:, 1:] - d[:, :-1]), np.abs(d[1:, :] - d[:-1, :])
        jump[:, 1:] = dx
        jump[:, :-1] = np.maximum(jump[:, :-1], dx)
        jump[1:, :] = np.maximum(jump[1:, :], dy)
        jump[:-1, :] = np.maximum(jump[:-1, :], dy)
        bad = (jump > 0.02 * d + 8) | (d > zmax * 1000) | (d < 250)
        bad = cv2.dilate(bad.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0     # flying pixels sit next to edges
        d[bad] = 0
        return d / 1000.0

    def points(self, d, step=1):
        z = d[::step, ::step]
        m = z > 0
        return np.stack([self.xg[::step, ::step][m] * z[m], self.yg[::step, ::step][m] * z[m], z[m]], 1)


def fuse(R, poses, ids, voxel, trunc):
    vol = o3d.pipelines.integration.ScalableTSDFVolume(voxel_length=voxel, sdf_trunc=trunc,
                                                       color_type=o3d.pipelines.integration.TSDFVolumeColorType.NoColor)
    blank = o3d.geometry.Image(np.zeros((R.h, R.w, 3), np.uint8))
    for n, i in enumerate(ids):
        rgbd = o3d.geometry.RGBDImage.create_from_color_and_depth(blank, o3d.geometry.Image(R.depth(i)), depth_scale=1.0,
                                                                  depth_trunc=5.0, convert_rgb_to_intensity=False)
        vol.integrate(rgbd, R.intr, np.linalg.inv(poses[i]))
    return vol


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("rec", nargs="?", help="recording folder (default: newest with poses.npz)")
    ap.add_argument("--voxel", type=float, default=0.008, help="final surface resolution in metres")
    ap.add_argument("--passes", type=int, default=2, help="rounds of re-aligning frames against the fused model")
    a = ap.parse_args()
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    rec = a.rec or max((os.path.dirname(f) for f in glob.glob(os.path.join(here, "recordings", "rec_*", "poses.npz"))),
                       key=os.path.getmtime, default=None)
    if not rec:
        raise SystemExit("no recording with poses.npz; run: python3 tools/build_dataset.py")
    R = Recording(rec)
    z = np.load(os.path.join(rec, "poses.npz"))
    poses = dict(zip(z["ids"].tolist(), z["T"].astype(np.float64)))
    ids = sorted(poses)
    log(f"{len(ids)} tracked frames, depth {R.w}x{R.h}")

    for p in range(a.passes):
        vol = fuse(R, poses, ids[::3], 0.02 if p == 0 else 0.012, 0.06 if p == 0 else 0.04)
        model = vol.extract_point_cloud()
        model = model.voxel_down_sample(0.015)
        log(f"pass {p + 1}: coarse model {len(model.points):,} points; re-aligning every frame against it")
        before, after, moved = [], [], []
        est = o3d.pipelines.registration.TransformationEstimationPointToPlane()
        crit = o3d.pipelines.registration.ICPConvergenceCriteria(max_iteration=20)
        for i in ids:
            src = o3d.geometry.PointCloud(o3d.utility.Vector3dVector(R.points(R.depth(i), 5)))
            if len(src.points) < 500:
                continue
            ev = o3d.pipelines.registration.evaluate_registration(src, model, 0.03, poses[i])
            r = o3d.pipelines.registration.registration_icp(src, model, 0.03, poses[i], est, crit)
            if r.fitness > 0.5 and r.fitness >= ev.fitness - 0.02:
                step = np.linalg.inv(poses[i]) @ r.transformation
                moved.append(np.linalg.norm(step[:3, 3]))
                before.append(ev.inlier_rmse)
                after.append(r.inlier_rmse)
                poses[i] = np.array(r.transformation)
        log(f"pass {p + 1}: fit to model {np.median(before) * 1000:.1f} mm -> {np.median(after) * 1000:.1f} mm, "
            f"frames moved by median {np.median(moved) * 1000:.1f} mm (max {np.max(moved) * 1000:.0f} mm)")

    out = os.path.join(rec, "recon")
    os.makedirs(out, exist_ok=True)
    np.savez(os.path.join(out, "poses.npz"), ids=np.array(ids), T=np.stack([poses[i] for i in ids]), down=z["down"],
             still_ids=z["still_ids"], sharp=z["sharp"])
    log(f"fusing all {len(ids)} frames at {a.voxel * 1000:.0f} mm")
    vol = fuse(R, poses, ids, a.voxel, max(0.03, a.voxel * 4))
    mesh = vol.extract_triangle_mesh()
    log(f"raw mesh {len(mesh.triangles):,} triangles")
    tc, tn, _ = mesh.cluster_connected_triangles()
    tn = np.asarray(tn)
    mesh.remove_triangles_by_mask(tn[np.asarray(tc)] < 2000)            # floating crumbs
    mesh.remove_unreferenced_vertices()
    mesh.compute_vertex_normals()
    o3d.io.write_triangle_mesh(os.path.join(out, "mesh.ply"), mesh)
    ext = mesh.get_axis_aligned_bounding_box().get_extent()
    log(f"wrote {os.path.join(out, 'mesh.ply')}: {len(mesh.triangles):,} triangles, surface {mesh.get_surface_area():.1f} m2, "
        f"extent {ext[0]:.1f} x {ext[1]:.1f} x {ext[2]:.1f} m")
