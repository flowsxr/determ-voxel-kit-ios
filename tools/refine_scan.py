#!/usr/bin/env python3
"""Turn a saved voxel scan (scans/room_*.ply) into a clean, smooth, coloured surface mesh.

    .venv/bin/python tools/refine_scan.py [scans/room_XXXX.ply] [--detail 9]

With no file it takes the newest scan. Writes <name>_mesh.ply next to it; view it with
    python3 tools/view_mesh.py      (http://127.0.0.1:8767)

Steps: drop stray points -> level the room with gravity guessed from the floor/ceiling -> estimate
surface normals -> Poisson surface reconstruction -> trim the parts Poisson invented -> light smoothing.
Needs Open3D (installed in ./.venv).
"""
import argparse
import glob
import os
import sys
import time

import numpy as np
import open3d as o3d


def log(msg):
    print(f"[{time.time() - T0:5.1f}s] {msg}", flush=True)


def level(pcd):
    """Rotate so the dominant near-vertical surface normal (floor / ceiling) becomes exactly +y."""
    n = np.asarray(pcd.normals)
    near = np.abs(n[:, 1]) > 0.85                        # the scan's y axis is already roughly vertical
    if near.sum() < 1000:
        return np.eye(3)
    v = n[near] * np.sign(n[near, 1])[:, None]
    up = v.mean(0)
    for _ in range(3):                                   # tighten around the main cluster
        keep = v @ (up / np.linalg.norm(up)) > 0.97
        up = v[keep].mean(0)
    up /= np.linalg.norm(up)
    axis = np.cross(up, [0, 1, 0])
    s = np.linalg.norm(axis)
    if s < 1e-6:
        return np.eye(3)
    R = o3d.geometry.get_rotation_matrix_from_axis_angle(axis / s * np.arcsin(min(s, 1.0)))
    pcd.rotate(R, center=(0, 0, 0))
    return R


if __name__ == "__main__":
    T0 = time.time()
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("scan", nargs="?", help="voxel scan .ply (default: newest in ./scans)")
    ap.add_argument("--detail", type=int, default=9, help="Poisson depth: 8 coarse, 9 default, 10 fine and slow")
    ap.add_argument("--triangles", type=int, default=600000, help="simplify the result to about this many triangles")
    a = ap.parse_args()
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = a.scan or max((f for f in glob.glob(os.path.join(here, "scans", "room_*.ply")) if "_mesh" not in f),
                        key=os.path.getmtime, default=None)
    if not src:
        sys.exit("no scan found in ./scans")

    pcd = o3d.io.read_point_cloud(src)
    log(f"loaded {len(pcd.points):,} points from {os.path.basename(src)}")
    voxel = float(np.median(pcd.compute_nearest_neighbor_distance()[:20000]))
    log(f"point spacing {voxel * 100:.1f} cm")

    # 1. stray points: anything without enough close neighbours, then anything unusually far from its neighbours
    pcd, _ = pcd.remove_radius_outlier(nb_points=10, radius=voxel * 3)
    pcd, _ = pcd.remove_statistical_outlier(nb_neighbors=24, std_ratio=2.5)
    log(f"{len(pcd.points):,} points after removing strays")

    # 2. normals, pointing back toward where the camera was (inside the room)
    pcd.estimate_normals(o3d.geometry.KDTreeSearchParamHybrid(radius=voxel * 5, max_nn=40))
    pcd.orient_normals_towards_camera_location(np.asarray(pcd.points).mean(0))
    R = level(pcd)
    log(f"levelled by {np.degrees(np.arccos(np.clip((np.trace(R) - 1) / 2, -1, 1))):.1f} degrees")

    # 3. the voxel grid makes surfaces stair-stepped: slide each point onto its neighbourhood's plane
    pts, nrm = np.asarray(pcd.points), np.asarray(pcd.normals)
    tree = o3d.geometry.KDTreeFlann(pcd)
    sample = pcd.voxel_down_sample(voxel * 1.0)
    P = np.asarray(sample.points).copy()
    for i in range(len(P)):
        _, idx, _ = tree.search_hybrid_vector_3d(P[i], voxel * 4, 40)
        if len(idx) >= 6:
            c, n = pts[idx].mean(0), nrm[idx].mean(0)
            ln = np.linalg.norm(n)
            if ln > 1e-6:
                n /= ln
                P[i] -= n * ((P[i] - c) @ n)
    sample.points = o3d.utility.Vector3dVector(P)
    sample.estimate_normals(o3d.geometry.KDTreeSearchParamHybrid(radius=voxel * 5, max_nn=40))
    sample.orient_normals_towards_camera_location(P.mean(0))
    log("smoothed the voxel stair-steps")

    # 4. surface
    mesh, dens = o3d.geometry.TriangleMesh.create_from_point_cloud_poisson(
        sample, depth=a.detail, scale=1.05, linear_fit=False, n_threads=1)    # multi-threaded Poisson can abort with "Failed to close loop"
    dens = np.asarray(dens)
    log(f"Poisson surface: {len(mesh.triangles):,} triangles")

    # 5. Poisson closes every gap with a balloon skin; keep only surface that has real points next to it
    d = np.asarray(o3d.geometry.PointCloud(mesh.vertices).compute_point_cloud_distance(sample))
    mesh.remove_vertices_by_mask((d > voxel * 2.5) | (dens < np.quantile(dens, 0.02)))
    tri_c, tri_n, _ = mesh.cluster_connected_triangles()
    tri_c, tri_n = np.asarray(tri_c), np.asarray(tri_n)
    mesh.remove_triangles_by_mask(tri_n[tri_c] < 300)          # crumbs
    mesh.remove_unreferenced_vertices()
    log(f"trimmed to {len(mesh.triangles):,} triangles")

    # 6. finish
    mesh = mesh.filter_smooth_taubin(number_of_iterations=8)
    if len(mesh.triangles) > a.triangles:
        mesh = mesh.simplify_quadric_decimation(a.triangles)
    mesh.remove_degenerate_triangles()
    mesh.remove_unreferenced_vertices()
    mesh.compute_vertex_normals()
    out = src[:-4] + "_mesh.ply"
    o3d.io.write_triangle_mesh(out, mesh, write_ascii=False)
    size = np.asarray(mesh.get_axis_aligned_bounding_box().get_extent())
    log(f"wrote {out}: {len(mesh.vertices):,} vertices, {len(mesh.triangles):,} triangles, "
        f"{size[0]:.1f} x {size[1]:.1f} x {size[2]:.1f} m")
