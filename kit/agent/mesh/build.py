"""Build a coloured 3D mesh from a recording, on the kit itself.

    <mesh env>/bin/python -m kit.agent.mesh.build /path/to/rec_YYYYMMDD_HHMMSS [--voxel 0.01]

Steps:
  1. work out where the camera was for each still (depth frame + colour picture, ten a second): the gyroscope gives
     the turn between frames, and matching each depth frame to a recent key frame (ICP) gives the rest
  2. fuse a coarse model and re-align every frame against it, which takes out most of the drift
  3. fuse every frame, with its colours, into a fine model (TSDF)
  4. close the gaps the depth camera leaves in floors, ceilings and walls, and fuse those in too (surface.py)
  5. take the surface out as triangles, drop floating crumbs, press the flat parts flat, stand the model upright
  6. paint it from the colour stills into one photo texture (texture.py), where this machine can

Writes into <rec>/mesh: mesh.bin (colour per corner, see geometry.write_mesh), model.glb (photo texture, when step 6
ran), surface.npz and poses.npz (what pack.py needs) and info.json. Progress goes to stdout as lines "PROGRESS <percent> <what>". Python 3.8, numpy, Open3D
(processor only on this kit), Pillow; torch for step 6."""
import argparse
import json
import mmap
import os
import struct
import sys
import time
import zlib

import numpy as np
import open3d as o3d
from PIL import Image

from . import geometry as g
from . import glb, surface, texture
from ..mahony import ACCEL, Mahony

T0 = time.time()
IMU_TO_DEPTH = [[0, -1, 0], [0.1045, 0, 0.9945], [-0.9945, 0, 0.1045]]      # this camera model's, if the file lacks it
MAX_TRIANGLES = 400_000          # a phone draws this smoothly and the file stays near 10 MB
TEXTURED_TRIANGLES = 150_000     # the textured model needs fewer: the photo carries the detail


class BuildError(Exception):
    """A recording a model cannot be made from. The text is shown to the person as it is."""


def progress(percent, what):
    print("PROGRESS %d %s" % (percent, what), flush=True)


def log(msg):
    print("[%6.1fs] %s" % (time.time() - T0, msg), flush=True)


def qrot(q):
    w, x, y, z = q
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
                     [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
                     [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)]])


class Recording:
    """A recording's depth frames as corrected (pinhole) images in metres, and its stills."""

    def __init__(self, rec):
        self.rec = rec
        self.cal = json.load(open(os.path.join(rec, "calib.json")))
        d = self.cal["depth"]
        self.w, self.h, self.K = d["w"], d["h"], np.array(d["K"])
        self.mx, self.my = g.undistort_map(self.K, d["dist_opencv_k1k2p1p2k3k4k5k6"], self.w, self.h)
        self._file = open(os.path.join(rec, "depth.bin"), "rb")
        self.blob = mmap.mmap(self._file.fileno(), 0, access=mmap.ACCESS_READ)      # recordings run to gigabytes
        self.rows = [r for r in g.rows(rec) if r[2] + r[3] <= len(self.blob)]      # a power cut can end the file mid-frame
        self.by_index = {r[0]: r for r in self.rows}
        self.intr = o3d.camera.PinholeCameraIntrinsic(self.w, self.h, self.K[0, 0], self.K[1, 1], self.K[0, 2], self.K[1, 2])
        u, v = np.meshgrid(np.arange(self.w), np.arange(self.h))
        self.xg, self.yg = (u - self.K[0, 2]) / self.K[0, 0], (v - self.K[1, 2]) / self.K[1, 1]
        E = np.eye(4)
        E[:3, :3] = np.array(self.cal.get("imu_to_depth", IMU_TO_DEPTH))
        self.E = g.rigid(E)[:3, :3]
        self.registration = g.ColourRegistration(self.cal, scale=0.25)

    def depth(self, idx, zmax=4.5):
        _, _, off, ln, _ = self.by_index[idx]
        try:
            mm = np.frombuffer(zlib.decompress(self.blob[off:off + ln]), "<u2").reshape(self.h, self.w)
        except (zlib.error, ValueError):
            return np.zeros((self.h, self.w), np.float32)                          # a damaged frame: nothing seen
        return g.clean_depth(g.remap_nearest(mm, self.mx, self.my), zmax)

    def points(self, d, step=1):
        z = d[::step, ::step]
        m = z > 0
        return np.stack([self.xg[::step, ::step][m] * z[m], self.yg[::step, ::step][m] * z[m], z[m]], 1)

    def picture(self, idx):
        """The still taken with frame idx, decoded at a quarter size (960 x 540), which the decoder does cheaply."""
        im = Image.open(os.path.join(self.rec, "color", "%06d.jpg" % idx))
        im.draft("RGB", (self.registration.w, self.registration.h))
        a = np.asarray(im.convert("RGB"))
        if a.shape[:2] != (self.registration.h, self.registration.w):
            a = np.asarray(im.convert("RGB").resize((self.registration.w, self.registration.h)))
        return a

    def gyro(self, ids):
        """Orientation of the motion sensor at each frame in ids, and measured "up" in the depth camera's axes."""
        path = os.path.join(self.rec, "imu.bin")
        raw = open(path, "rb").read() if os.path.exists(path) else b""
        imu = list(struct.iter_unpack("<BQfff", raw[:len(raw) - len(raw) % 21]))   # the last sample may be cut short
        times = {i: self.by_index[i][1] for i in ids}
        mid = self.rows[len(self.rows) // 2][1]
        scale = 1000 if imu and imu[len(imu) // 2][1] < mid / 100 else 1     # this camera stamps IMU data in ms
        f, k, R, up = Mahony(), 0, {}, {}
        for i in ids:
            while k < len(imu) and imu[k][1] * scale <= times[i]:
                kind, t, x, y, z = imu[k]
                f.update(kind, t, x, y, z)
                k += 1
            if f.q is not None:
                R[i] = qrot(f.q)
                up[i] = self.E @ np.array(f.up_body())
        return R, up


def cloud(points, voxel=None, normals=False):
    pc = o3d.geometry.PointCloud(o3d.utility.Vector3dVector(points))
    if voxel:
        pc = pc.voxel_down_sample(voxel)
    if normals:
        pc.estimate_normals(o3d.geometry.KDTreeSearchParamHybrid(radius=0.08, max_nn=24))
    return pc


def track(R, ids):
    """Camera pose (camera -> world, 4x4) for each frame in ids that could be placed. The world is the first placed
    frame's camera. A frame that sees too little, or cannot be matched, is left out: its position would be a guess,
    and fusing a guess puts walls where there are none. The gyroscope carries the direction across such gaps."""
    est = o3d.pipelines.registration.TransformationEstimationPointToPlane()
    crit = o3d.pipelines.registration.ICPConvergenceCriteria(max_iteration=25)
    gyro, up = R.gyro(ids)
    poses, key, key_T, last, last_T, lost = {}, None, None, None, None, 0
    for n, i in enumerate(ids):
        if n % 20 == 0:
            progress(5 + 30 * n // len(ids), "Following the camera")
        d = R.depth(i)
        pts = R.points(d, 4)
        guess = None
        if last_T is not None:
            guess = last_T.copy()
            if i in gyro and last in gyro:                 # how the camera turned since the last frame, from the gyroscope
                guess[:3, :3] = guess[:3, :3] @ (R.E @ (gyro[last].T @ gyro[i]) @ R.E.T)
            guess = g.rigid(guess)
            last, last_T = i, guess
        if len(pts) < 800:
            lost += 1
            continue
        if key is None:
            T = np.eye(4)
        else:
            r = o3d.pipelines.registration.registration_icp(cloud(pts, 0.03), key, 0.08, guess, est, crit)
            if r.fitness < 0.35:
                lost += 1
                continue
            T = g.rigid(r.transformation)
        poses[i] = T
        last, last_T = i, T
        if key is None or np.linalg.norm(T[:3, 3] - key_T[:3, 3]) > 0.15 or \
                np.degrees(np.arccos(np.clip((np.trace(key_T[:3, :3].T @ T[:3, :3]) - 1) / 2, -1, 1))) > 10:
            key = cloud(R.points(d, 2) @ T[:3, :3].T + T[:3, 3], 0.02, normals=True)
            key.orient_normals_towards_camera_location(T[:3, 3])
            key_T = T
    ups = [poses[i][:3, :3] @ up[i] for i in ids if i in poses and i in up]
    world_up = np.mean(ups[len(ups) // 10:], 0) if ups else np.array([0.0, -1.0, 0.0])
    return poses, world_up, lost


def fuse(R, poses, ids, voxel, trunc, colour, lo=0, hi=0, what=""):
    kind = o3d.pipelines.integration.TSDFVolumeColorType
    vol = o3d.pipelines.integration.ScalableTSDFVolume(voxel_length=voxel, sdf_trunc=trunc,
                                                       color_type=kind.RGB8 if colour else kind.NoColor)
    blank = np.zeros((R.h, R.w, 3), np.uint8)
    for n, i in enumerate(ids):
        d = R.depth(i)
        rgb = np.ascontiguousarray(R.registration.colours(d, R.picture(i))) if colour else blank
        rgbd = o3d.geometry.RGBDImage.create_from_color_and_depth(o3d.geometry.Image(rgb), o3d.geometry.Image(d), depth_scale=1.0,
                                                                  depth_trunc=5.0, convert_rgb_to_intensity=False)
        vol.integrate(rgbd, R.intr, np.linalg.inv(poses[i]))
        if what and n % 10 == 0:
            progress(lo + (hi - lo) * n // len(ids), what)
    return vol


def refine(R, poses, ids):
    """Re-align every frame against a coarse model fused from all of them.

    The model is kept sparse (3 cm): Open3D indexes the whole target afresh for every frame it matches, and on this
    processor that indexing, not the matching, is what takes the time."""
    model = fuse(R, poses, ids[::2], 0.02, 0.06, False).extract_point_cloud().voxel_down_sample(0.03)
    if len(model.points) < 2000:
        return
    est = o3d.pipelines.registration.TransformationEstimationPointToPlane()
    crit = o3d.pipelines.registration.ICPConvergenceCriteria(max_iteration=12)
    fit, moved = [], []
    for n, i in enumerate(ids):
        src = cloud(R.points(R.depth(i), 8))                # a few thousand points pin a frame down well enough
        if len(src.points) < 300:
            continue
        r = o3d.pipelines.registration.registration_icp(src, model, 0.04, poses[i], est, crit)
        step = np.linalg.norm(np.array(r.transformation)[:3, 3] - poses[i][:3, 3])
        if r.fitness > 0.6 and step < 0.15:                 # a big jump means it latched onto the wrong surface
            fit.append(r.inlier_rmse)
            moved.append(step)
            poses[i] = g.rigid(r.transformation)
        if n % 20 == 0:
            progress(40 + 20 * n // len(ids), "Tightening the path")
    if fit:
        log("re-aligned %d of %d frames to the coarse model: fit %.1f mm, moved by median %.1f mm"
            % (len(fit), len(ids), np.median(fit) * 1000, np.median(moved) * 1000))


def extent(R, poses, ids):
    """Roughly how far across the scanned scene is, in metres, from a sparse sample of what the camera saw."""
    lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
    for i in ids[::max(1, len(ids) // 40)]:
        p = R.points(R.depth(i), 16)
        if len(p):
            w = p @ poses[i][:3, :3].T + poses[i][:3, 3]
            lo, hi = np.minimum(lo, w.min(0)), np.maximum(hi, w.max(0))
    return float(np.max(hi - lo)) if np.isfinite(lo).all() else 0.0


def build(rec, voxel=None, passes=1, out=None, fill=True, textured=True, texture_size=None):
    try:
        R = Recording(rec)
    except (OSError, ValueError, KeyError) as e:
        raise BuildError("this recording is incomplete and cannot be made into a model") from e
    stills = [r[0] for r in R.rows if r[4] and os.path.exists(os.path.join(rec, "color", "%06d.jpg" % r[0]))]
    if len(stills) < 10:
        raise BuildError("this recording is too short to build a model from")
    progress(2, "Reading the recording")
    poses, up, lost = track(R, stills)
    ids = [i for i in stills if i in poses]
    if len(ids) < 10 or len(ids) < 0.6 * len(stills):
        raise BuildError("could not follow the camera for most of this recording: move more slowly, and keep furniture "
                         "or corners in view")
    path = sum(np.linalg.norm(poses[a][:3, 3] - poses[b][:3, 3]) for a, b in zip(ids, ids[1:]))
    log("placed %d of %d frames, camera moved %.1f m" % (len(ids), len(stills), path))
    tracked = len(ids)
    ids = g.frames_to_fuse(poses, ids)
    voxel = voxel or g.voxel_for(extent(R, poses, ids))
    log("fusing %d of them at %.0f mm" % (len(ids), voxel * 1000))
    for _ in range(passes):
        refine(R, poses, ids)
    vol = fuse(R, poses, ids, voxel, max(0.03, voxel * 4), True, 60, 76, "Building the surface")
    progress(76, "Closing gaps")
    mesh = vol.extract_triangle_mesh()
    log("raw mesh %d triangles" % len(mesh.triangles))
    if len(mesh.triangles) == 0:
        raise BuildError("no surface came out of this recording")
    found, closed = [], 0.0
    if fill:
        mesh.compute_vertex_normals()
        P, N = np.asarray(mesh.vertices), np.asarray(mesh.vertex_normals)
        found = surface.planes(P, N)
        views = ((poses[i][:3, 3], R.points(R.depth(i), 6) @ poses[i][:3, :3].T + poses[i][:3, 3]) for i in ids[::2])
        gaps = surface.patches(P, N, found, up, views, colours=np.asarray(mesh.vertex_colors))
        closed = sum(p["area_m2"] for p in gaps)
        if gaps:
            surface.fuse_patches(vol, gaps, R.K, R.w, R.h)
            mesh = vol.extract_triangle_mesh()
        log("%d flat surfaces; closed %.1f m2 of gaps in them" % (len(found), closed))
    del vol
    progress(80, "Tidying")
    tc, _, ta = mesh.cluster_connected_triangles()
    ta = np.asarray(ta)
    mesh.remove_triangles_by_mask(ta[np.asarray(tc)] < max(0.05, 0.002 * ta.max()))       # floating crumbs
    mesh.remove_unreferenced_vertices()
    if found:
        mesh.compute_vertex_normals()
        mesh.vertices = o3d.utility.Vector3dVector(surface.flatten(mesh.vertices, mesh.vertex_normals, found))
    out = out or os.path.join(rec, "mesh")
    os.makedirs(out, exist_ok=True)
    info = {"frames": tracked, "fused": len(ids), "left_out": lost, "path_m": round(float(path), 2), "voxel_mm": voxel * 1000,
            "flat_surfaces": len(found), "gaps_closed_m2": round(closed, 1)}

    # the photo-textured model
    glb_path = os.path.join(out, "model.glb")
    if os.path.exists(glb_path):
        os.remove(glb_path)                               # never leave an older model beside a newer mesh
    if len(mesh.triangles) > MAX_TRIANGLES:
        progress(81, "Thinning the triangles")
        mesh = mesh.simplify_quadric_decimation(MAX_TRIANGLES)       # once, and the lighter surface below starts from this

    # the lighter surface the texture goes on, kept as measured (not yet stood upright) so that a machine with more
    # memory can paint it again, more sharply, from the same stills (see pack.py)
    light = mesh.simplify_quadric_decimation(TEXTURED_TRIANGLES) if len(mesh.triangles) > TEXTURED_TRIANGLES else o3d.geometry.TriangleMesh(mesh)
    light.remove_degenerate_triangles()
    light.remove_unreferenced_vertices()
    light.compute_vertex_normals()
    np.savez(os.path.join(out, "surface.npz"), V=np.asarray(light.vertices, np.float32), F=np.asarray(light.triangles, np.int32),
             N=np.asarray(light.vertex_normals, np.float32), C=(np.asarray(light.vertex_colors) * 255).astype(np.uint8))
    if textured:
        try:
            V, F, uv, N, jpeg, tinfo = texture.build(light, rec, R.cal, {i: poses[i] for i in ids}, size=texture_size, log=log,
                                                     progress=lambda f: progress(82 + int(14 * f), "Painting from the photos"))
            Vu, turn = g.upright(V, up)
            glb.write(glb_path, Vu, F, uv, jpeg, (N @ turn.T).astype(np.float32))
            info.update(tinfo, textured=True, glb_bytes=os.path.getsize(glb_path), glb_triangles=int(len(F)))
            log("wrote %s (%.1f MB)" % (glb_path, os.path.getsize(glb_path) / 1e6))
            del V, F, uv, N, jpeg
        except texture.TextureUnavailable as e:
            info.update(textured=False, textured_why=str(e))
            log("no photo texture: %s" % e)
    del light

    progress(98, "Saving")
    vertices, _ = g.upright(np.asarray(mesh.vertices), up)
    colours = (np.asarray(mesh.vertex_colors) * 255).clip(0, 255).astype(np.uint8)
    g.write_mesh(os.path.join(out, "mesh.bin"), vertices, colours, np.asarray(mesh.triangles))
    size = vertices.max(0) - vertices.min(0)
    info.update(vertices=len(vertices), triangles=len(mesh.triangles), size_m=[round(float(s_), 2) for s_ in size],
                area_m2=round(float(mesh.get_surface_area()), 1), seconds=round(time.time() - T0, 1),
                bytes=os.path.getsize(os.path.join(out, "mesh.bin")))
    np.savez(os.path.join(out, "poses.npz"), ids=np.array(ids), T=np.stack([poses[i] for i in ids]), up=up)
    with open(os.path.join(out, "info.json.part"), "w") as f:
        json.dump(info, f)
    os.replace(os.path.join(out, "info.json.part"), os.path.join(out, "info.json"))
    progress(100, "Done")
    log("wrote %s: %s" % (os.path.join(out, "mesh.bin"), json.dumps(info)))
    return info


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("rec", help="recording folder")
    ap.add_argument("--voxel", type=float, default=None, help="surface resolution in metres (default: by length)")
    ap.add_argument("--passes", type=int, default=1, help="rounds of re-aligning frames against the fused model")
    ap.add_argument("--out", help="folder to write into (default: <recording>/mesh)")
    ap.add_argument("--no-fill", action="store_true", help="leave the gaps in floors, ceilings and walls open")
    ap.add_argument("--no-texture", action="store_true", help="colour per corner only, no photo texture")
    ap.add_argument("--texture-size", type=int, default=None, help="texture width in pixels (default: by surface area)")
    a = ap.parse_args()
    try:
        build(a.rec, a.voxel, a.passes, a.out, not a.no_fill, not a.no_texture, a.texture_size)
    except BuildError as e:
        print("ERROR %s" % e, flush=True)                  # the one line the agent shows to the person
        sys.exit(1)
    except MemoryError:
        print("ERROR this recording is too large to build on the kit", flush=True)
        sys.exit(1)
    except Exception:
        import traceback
        traceback.print_exc()
        print("ERROR the 3D builder hit a problem with this recording", flush=True)
        sys.exit(1)
    sys.exit(0)
