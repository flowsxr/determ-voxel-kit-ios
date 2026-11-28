"""The cloud pack: the small part of a recording a bigger machine needs to paint the model again, more sharply.

    <python> -m kit.agent.mesh.pack /path/to/rec_YYYYMMDD_HHMMSS pack.tar        gather (on the kit)
    <python> -m kit.agent.mesh.pack --paint <unpacked folder> model.glb [size]   paint (on the bigger machine)

The pack holds the built surface, the camera path, the calibration and only the stills the build used: for a
one-minute scan about 140 MB, against about 800 MB for the recording. The depth frames stay on the kit; the surface
stands in for them."""
import json
import os
import sys
import tarfile

import numpy as np
import open3d as o3d

from . import geometry as g
from . import glb, texture


class PackError(Exception):
    """This recording has no built model to pack. The text is shown to the person as it is."""


def members(rec):
    """(path on disk, name in the pack) for everything that goes in."""
    mesh = os.path.join(rec, "mesh")
    need = [os.path.join(rec, "calib.json"), os.path.join(mesh, "surface.npz"), os.path.join(mesh, "poses.npz")]
    if not all(os.path.exists(p) for p in need):
        raise PackError("make the 3D model of this recording first")
    out = [(need[0], "calib.json"), (need[1], "mesh/surface.npz"), (need[2], "mesh/poses.npz")]
    for i in np.load(need[2])["ids"].tolist():
        still = os.path.join(rec, "color", "%06d.jpg" % i)
        if os.path.exists(still):
            out.append((still, "color/%06d.jpg" % i))
    return out


def write(rec, path):
    """Write the pack for recording `rec` to `path` (a .tar; the stills are JPEGs already). Returns its size in bytes."""
    with tarfile.open(path + ".part", "w") as t:
        for src, name in members(rec):
            t.add(src, arcname=name)
    os.replace(path + ".part", path)
    return os.path.getsize(path)


def paint(folder, out, size=None, log=lambda m: None, progress=lambda f: None):
    """Paint the surface in an unpacked pack `folder` and write the textured model to `out`. Returns the facts."""
    z = np.load(os.path.join(folder, "mesh", "surface.npz"))
    mesh = o3d.geometry.TriangleMesh(o3d.utility.Vector3dVector(z["V"].astype(np.float64)), o3d.utility.Vector3iVector(z["F"]))
    mesh.vertex_normals = o3d.utility.Vector3dVector(z["N"].astype(np.float64))
    mesh.vertex_colors = o3d.utility.Vector3dVector(z["C"].astype(np.float64) / 255)
    p = np.load(os.path.join(folder, "mesh", "poses.npz"))
    poses = {i: T for i, T in zip(p["ids"].tolist(), p["T"]) if os.path.exists(os.path.join(folder, "color", "%06d.jpg" % i))}
    cal = json.load(open(os.path.join(folder, "calib.json")))
    V, F, uv, N, jpeg, info = texture.build(mesh, folder, cal, poses, size=size, log=log, progress=progress)
    Vu, turn = g.upright(V, p["up"])
    glb.write(out, Vu, F, uv, jpeg, (N @ turn.T).astype(np.float32))
    info.update(glb_bytes=os.path.getsize(out), glb_triangles=int(len(F)))
    return info


if __name__ == "__main__":
    a = sys.argv[1:]
    try:
        if a and a[0] == "--paint":
            print(json.dumps(paint(a[1], a[2], int(a[3]) if len(a) > 3 else None, log=lambda m: print(m, flush=True))))
        else:
            print("%d bytes" % write(a[0], a[1]))
    except PackError as e:
        print("ERROR %s" % e)
        sys.exit(1)
