"""THROWAWAY TEST: where does the kit's model lose surface compared with a Scaniverse scan of the same room?

    <python> -m kit.spike.coverage_spike <recording> [scaniverse.npz]
Runs the builder's own steps and reports surface area at each stage, split into floor / ceiling / walls."""
import sys

import numpy as np
import open3d as o3d

from kit.agent.mesh import build as b
from kit.agent.mesh import geometry as g


def split(V, F, up):
    V, F = np.asarray(V, np.float64), np.asarray(F)
    n = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    a = np.linalg.norm(n, axis=1) / 2
    c = (n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)) @ up
    return a.sum(), a[c > 0.8].sum(), a[c < -0.8].sum(), a[np.abs(c) <= 0.8].sum()


def line(name, V, F, up):
    t, fl, ce, wa = split(V, F, up)
    print("%-44s total %5.1f m2 | facing up (floor, tops) %5.1f | facing down (ceiling) %5.1f | walls and sides %5.1f | %d tris" % (name, t, fl, ce, wa, len(F)), flush=True)


if __name__ == "__main__":
    rec = sys.argv[1]
    if len(sys.argv) > 2:
        z = np.load(sys.argv[2])
        line("Scaniverse", z["V"], z["F"], np.array([0.0, 1.0, 0.0]))
    b.progress = lambda *a: None
    R = b.Recording(rec)
    stills = [r[0] for r in R.rows if r[4]]
    poses, up, lost = b.track(R, stills)
    allids = [i for i in stills if i in poses]
    ids = g.frames_to_fuse(poses, allids)
    b.refine(R, poses, ids)
    for name, use, voxel in (("kit as built: %d frames, 15 mm" % len(ids), ids, 0.015),):
        vol = b.fuse(R, poses, use, voxel, max(0.03, voxel * 4), True)
        mesh = vol.extract_triangle_mesh()
        line(name + ", raw", mesh.vertices, mesh.triangles, up)
        tc, tn, _ = mesh.cluster_connected_triangles()
        tc, tn = np.asarray(tc), np.asarray(tn)
        for label, floor_ in (("  after dropping crumbs (today's rule)", max(200, tn.max() // 200)), ("  dropping only tiny crumbs (<50 tris)", 50)):
            keep = tn[tc] >= floor_
            line(label, mesh.vertices, np.asarray(mesh.triangles)[keep], up)
            print("      pieces kept: %d of %d" % ((tn >= floor_).sum(), len(tn)))
    # how much of what the camera saw ever made it into the surface: seen area from single frames
    seen = o3d.geometry.PointCloud()
    for i in ids[::3]:
        p = R.points(R.depth(i), 4)
        seen += b.cloud(p @ poses[i][:3, :3].T + poses[i][:3, 3])
    seen = seen.voxel_down_sample(0.05)
    print("surface the depth camera returned readings for, at 5 cm cells: about %.1f m2" % (len(seen.points) * 0.05 * 0.05))
    cam = np.array([poses[i][:3, 3] for i in ids])
    print("camera positions spanned %s m; height range %.2f m" % (np.ptp(cam, 0).round(2), np.ptp(cam @ up)))
