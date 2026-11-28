"""THROWAWAY TEST, not product code: can a depth-from-photo model (Apple Depth Pro 2) fill what the depth camera misses?

    python -m kit.spike.depth_model_spike <recording> <out folder> [--model depthpro2-l] [--size 1920]

Runs on a GPU machine (CUDA) with this repo, the recording, open3d, opencv-python-headless and depth_pro_2.
For every frame the builder fuses it
  1. predicts depth from the colour still, given the colour camera's focal length
  2. compares it with the depth camera's reading of the same pixels (seen from the colour camera), before and after
     one scale per still, and, where the depth camera has nothing, with the builder's finished surface
  3. keeps the prediction only where the depth camera has nothing, scaled per still, as extra depth to fuse
Then builds four models the builder's way: depth camera only; + flat patches (as now); + the model's depth;
+ both. Writes result.json, a .ply per model (upright, colour per corner) and side-by-side pictures in frames/.
Weights are for research use only (Apple's licence): this is a measurement, not something to ship.

Result, 2026-11-29, bedroom walk rec_20261128_025600, depthpro2-h on an L40S (0.25 s and 7.4 GB per 1920 still):
- Depth in metres as given: 24 cm median off the depth camera. The scale is wrong by a different amount in each
  still (x0.81 to x1.29, 10th to 90th percentile), so one correction for the whole recording does not work.
- After one scale per still: 3.2 cm median, 11.6 cm at the 90th percentile. In the depth camera's holes, against the
  finished surface: 8 to 11 cm median, 30 cm at the 90th percentile. Walls come out slightly tilted: an error in
  shape that a scale cannot take out.
- Models (m2: total / facing up / facing down / walls / share in the largest piece):
    camera only                       53.6 /  6.3 /  7.2 / 40.1 / 67%
    camera + flat patches (as now)    81.5 / 17.6 / 17.0 / 46.8 / 99%
    camera + model, every hole       117.2 / 15.8 / 17.0 / 84.4 / 91%   layered walls, blobs in the room
    camera + model, only where the
      camera model has nothing        82.7 / 11.3 / 12.7 / 58.8 / 89%   floor and ceiling as Scaniverse (11.2 / 14.2),
                                                                         but some walls doubled about 20 cm apart
    + flat patches on top            122.9 / 27.2 / 26.2 / 69.5 / 94%   patch and model floors at different heights
  Scaniverse, same room: 72.8 total, 11.2 up, 14.2 down, 99% in one piece.
- Verdict: not good enough to fuse as it is. It would need each still's prediction fitted to the measured surface
  by more than a scale (tilt, or ICP against the camera's model) and fused at a lower weight. The flat patches stay."""
import argparse
import json
import os
import time

import cv2
import numpy as np
import open3d as o3d
import torch
from PIL import Image

from kit.agent.mesh import build as b
from kit.agent.mesh import geometry as g
from kit.agent.mesh import surface
from kit.spike.coverage_spike import split

FUSE_W = 480                      # colour-view depth used for fusing and for the comparisons (480 x 270)


def colour_pose(Td, cal):
    """Colour camera -> world, from the depth camera's pose and depth_to_color (p_colour = R p_depth + t)."""
    R = np.array(cal["depth_to_color"]["R"], np.float64)
    t = np.array(cal["depth_to_color"]["T_mm"], np.float64) / 1000
    inv = np.eye(4)
    inv[:3, :3], inv[:3, 3] = R.T, -R.T @ t
    return Td @ inv


def camera_depth_in_colour(R, idx, cal, K, w, h):
    """The depth camera's reading, moved into the (pinhole) colour view of size w x h; 0 = no reading."""
    p = R.points(R.depth(idx))
    Rm = np.array(cal["depth_to_color"]["R"], np.float64)
    t = np.array(cal["depth_to_color"]["T_mm"], np.float64) / 1000
    p = p @ Rm.T + t
    p = p[p[:, 2] > 0.1]
    u = np.rint(p[:, 0] / p[:, 2] * K[0, 0] + K[0, 2]).astype(np.int64)
    v = np.rint(p[:, 1] / p[:, 2] * K[1, 1] + K[1, 2]).astype(np.int64)
    ok = (u >= 0) & (u < w) & (v >= 0) & (v < h)
    out = np.full((h, w), np.inf, np.float32)
    np.minimum.at(out, (v[ok], u[ok]), p[ok, 2].astype(np.float32))      # nearest wins
    out[~np.isfinite(out)] = 0
    return out


def edges(d, rel=0.04):
    """Pixels beside a jump in depth (both sides), where a predicted depth smears foreground into background."""
    j = np.zeros(d.shape, bool)
    dx = np.abs(d[:, 1:] - d[:, :-1]) > rel * np.minimum(d[:, 1:], d[:, :-1])
    dy = np.abs(d[1:, :] - d[:-1, :]) > rel * np.minimum(d[1:, :], d[:-1, :])
    j[:, 1:] |= dx
    j[:, :-1] |= dx
    j[1:, :] |= dy
    j[:-1, :] |= dy
    return cv2.dilate(j.astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool)


def stats(pred, ref):
    e = np.abs(pred - ref)
    return {"n": int(len(e)), "median_cm": round(float(np.median(e)) * 100, 1) if len(e) else None,
            "p90_cm": round(float(np.percentile(e, 90)) * 100, 1) if len(e) else None,
            "median_rel_pct": round(float(np.median(e / ref)) * 100, 2) if len(e) else None}


def model_facts(mesh, up):
    mesh.compute_triangle_normals()
    V, F = np.asarray(mesh.vertices), np.asarray(mesh.triangles)
    total, upf, down, walls = split(V, F, up)
    tc, _, ta = mesh.cluster_connected_triangles()
    ta = np.asarray(ta)
    return {"area_m2": round(float(total), 1), "facing_up_m2": round(float(upf), 1), "facing_down_m2": round(float(down), 1),
            "walls_m2": round(float(walls), 1), "largest_piece_pct": round(100 * float(ta.max() / ta.sum()), 1), "triangles": int(len(F))}


def make(R, poses, ids, voxel, up, fills=None, patches=True):
    """The builder's surface steps (fuse, close gaps, tidy), with the model's depth fused in as well when `fills`."""
    vol = b.fuse(R, poses, ids, voxel, max(0.03, voxel * 4), True)
    for depth, rgb, intr, Tc in fills or ():
        rgbd = o3d.geometry.RGBDImage.create_from_color_and_depth(o3d.geometry.Image(rgb), o3d.geometry.Image(depth), depth_scale=1.0,
                                                                  depth_trunc=5.0, convert_rgb_to_intensity=False)
        vol.integrate(rgbd, intr, np.linalg.inv(Tc))
    mesh = vol.extract_triangle_mesh()
    found = []
    if patches:
        mesh.compute_vertex_normals()
        P, N = np.asarray(mesh.vertices), np.asarray(mesh.vertex_normals)
        found = surface.planes(P, N)
        views = ((poses[i][:3, 3], R.points(R.depth(i), 6) @ poses[i][:3, :3].T + poses[i][:3, 3]) for i in ids[::2])
        gaps = surface.patches(P, N, found, up, views, colours=np.asarray(mesh.vertex_colors))
        if gaps:
            surface.fuse_patches(vol, gaps, R.K, R.w, R.h)
            mesh = vol.extract_triangle_mesh()
    del vol
    tc, _, ta = mesh.cluster_connected_triangles()
    ta = np.asarray(ta)
    mesh.remove_triangles_by_mask(ta[np.asarray(tc)] < max(0.05, 0.002 * ta.max()))
    mesh.remove_unreferenced_vertices()
    if found:
        mesh.compute_vertex_normals()
        mesh.vertices = o3d.utility.Vector3dVector(surface.flatten(mesh.vertices, mesh.vertex_normals, found))
    return mesh


def colourise(d, lo=0.3, hi=4.5):
    import matplotlib
    a = (np.clip((d - lo) / (hi - lo), 0, 1) * 255).astype(np.uint8)
    out = (matplotlib.colormaps["turbo"](a)[..., :3] * 255).astype(np.uint8)
    out[~(d > 0)] = 0
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("rec")
    ap.add_argument("out")
    ap.add_argument("--model", default="depthpro2-l")
    ap.add_argument("--size", type=int, default=1920, help="width of the still given to the model")
    ap.add_argument("--fill-every", type=int, default=1, help="fuse the model's depth from one in this many frames")
    a = ap.parse_args()
    os.makedirs(os.path.join(a.out, "frames"), exist_ok=True)
    res, T0 = {"model": a.model, "input_width": a.size}, time.time()

    # 1. the builder as it is now: camera path, fused frames, its finished surface
    base = os.path.join(a.out, "baseline")
    info = b.build(a.rec, out=base, textured=False)
    res["builder"] = info
    p = np.load(os.path.join(base, "poses.npz"))
    ids, up = p["ids"].tolist(), p["up"]
    poses = {i: T for i, T in zip(ids, p["T"])}
    up = up / np.linalg.norm(up)
    R = b.Recording(a.rec)
    cal = R.cal
    voxel = info["voxel_mm"] / 1000
    sz = np.load(os.path.join(base, "surface.npz"))
    scene = o3d.t.geometry.RaycastingScene()
    scene.add_triangles(o3d.core.Tensor(sz["V"]), o3d.core.Tensor(sz["F"].astype(np.uint32)))
    fn = sz["N"]

    # the colour camera: full-size lens, the model's input size, and the small view used for fusing and comparing
    c = cal["color"]
    Kc, Dc = np.array(c["K"], np.float64), c["dist_opencv_k1k2p1p2k3k4k5k6"]
    s_in = a.size / c["w"]
    w_in, h_in = a.size, int(round(c["h"] * s_in))
    K_in = Kc.copy()
    K_in[:2] *= s_in
    mx, my = g.undistort_map(Kc, Dc, c["w"], c["h"])           # pinhole full size <- lens picture
    mx_in, my_in = cv2.resize(mx, (w_in, h_in)), cv2.resize(my, (w_in, h_in))
    s_f = FUSE_W / c["w"]
    w_f, h_f = FUSE_W, int(round(c["h"] * s_f))
    K_f = Kc.copy()
    K_f[:2] *= s_f
    intr_f = o3d.camera.PinholeCameraIntrinsic(w_f, h_f, K_f[0, 0], K_f[1, 1], K_f[0, 2], K_f[1, 2])
    u, v = np.meshgrid(np.arange(w_f, dtype=np.float64), np.arange(h_f, dtype=np.float64))
    rays_c = np.stack([(u - K_f[0, 2]) / K_f[0, 0], (v - K_f[1, 2]) / K_f[1, 1], np.ones_like(u)], -1).reshape(-1, 3)

    # 2. the model
    from depth_pro_2 import create_model_and_transforms
    t = time.time()
    model, transform = create_model_and_transforms(a.model)
    if hasattr(model, "eval"):
        model.eval()
    res["load_s"] = round(time.time() - t, 1)

    # the depth camera's own model, to tell what it saw from some still from what no still measured
    cam_mesh = make(R, poses, ids, voxel, up, None, False)
    cam_scene = o3d.t.geometry.RaycastingScene()
    cam_scene.add_triangles(o3d.core.Tensor(np.asarray(cam_mesh.vertices, np.float32)),
                            o3d.core.Tensor(np.asarray(cam_mesh.triangles, np.uint32)))

    per, fills, fills_gaps, infer_s = [], [], [], []
    show = set(ids[:: max(1, len(ids) // 10)])
    for n, i in enumerate(ids):
        im = np.asarray(Image.open(os.path.join(a.rec, "color", "%06d.jpg" % i)).convert("RGB"))
        pin = cv2.remap(im, mx_in, my_in, cv2.INTER_LINEAR)
        torch.cuda.synchronize()
        t = time.time()
        with torch.no_grad():
            d = model.infer(transform(pin), f_px=float(K_in[0, 0]))["depth"]
        torch.cuda.synchronize()
        infer_s.append(time.time() - t)
        d = d.float().squeeze().cpu().numpy()
        m = cv2.resize(d, (w_f, h_f), interpolation=cv2.INTER_AREA)
        rgb = cv2.resize(pin, (w_f, h_f), interpolation=cv2.INTER_AREA)
        cam = camera_depth_in_colour(R, i, cal, K_f, w_f, h_f)
        cam_seen = cv2.dilate((cam > 0).astype(np.uint8), np.ones((5, 5), np.uint8)).astype(bool)  # fill splat gaps
        ok = (cam > 0) & np.isfinite(m) & (m > 0.1)
        row = {"id": i, "camera_px_pct": round(100 * float((cam > 0).mean()), 1)}
        if ok.sum() < 2000:
            per.append(row)
            continue
        scale = float(np.median(cam[ok] / m[ok]))
        row.update(scale=round(scale, 4), raw=stats(m[ok], cam[ok]), scaled=stats(scale * m[ok], cam[ok]))
        ms = scale * m
        # where the camera had nothing: against the builder's finished surface (measured elsewhere, or a flat patch)
        Tc = colour_pose(poses[i], cal)
        rw = rays_c @ Tc[:3, :3].T
        rays = np.concatenate([np.broadcast_to(Tc[:3, 3], rw.shape), rw], 1).astype(np.float32)
        hit = scene.cast_rays(o3d.core.Tensor(rays))
        th = hit["t_hit"].numpy().reshape(h_f, w_f)                 # = depth along the colour camera's axis
        prim = hit["primitive_ids"].numpy().reshape(h_f, w_f)
        hole = ~cam_seen & np.isfinite(th) & (th < 4.5) & np.isfinite(ms)
        if hole.any():
            nrm = fn[sz["F"][np.minimum(prim[hole], len(sz["F"]) - 1), 0]] @ up
            level = np.abs(nrm) > 0.9
            row["holes"] = {"px_pct": round(100 * float(hole.mean()), 1), "all": stats(ms[hole], th[hole]),
                            "floor_ceiling": stats(ms[hole][level], th[hole][level]),
                            "other": stats(ms[hole][~level], th[hole][~level])}
        # stricter: scale against the camera's whole model as seen from here, and keep only what it has nothing for
        # (no surface on that line of sight, or the prediction is well in front of it: something it never measured)
        tc_ = cam_scene.cast_rays(o3d.core.Tensor(rays))["t_hit"].numpy().reshape(h_f, w_f)
        ref = np.isfinite(tc_) & (tc_ < 4.5) & np.isfinite(m) & (m > 0.1)
        if ref.sum() > 2000:
            s2 = float(np.median(tc_[ref] / m[ref]))
            ms2 = s2 * m
            row["scale_vs_model"] = round(s2, 4)
            row["vs_model_scaled"] = stats(ms2[ref], tc_[ref])
            keep2 = (~np.isfinite(tc_) | (ms2 < tc_ - 0.10)) & ~cam_seen & np.isfinite(ms2) & (ms2 > 0.3) & (ms2 < 4.5) & ~edges(ms2)
            row["gap_px_pct"] = round(100 * float(keep2.mean()), 1)
            if keep2.any():
                fills_gaps.append((np.where(keep2, ms2, 0).astype(np.float32), np.ascontiguousarray(rgb), intr_f, Tc))
            if i in show:
                Image.fromarray(np.concatenate([rgb, colourise(np.where(keep2, ms2, 0))], 1)).save(
                    os.path.join(a.out, "frames", "%06d_gaps.jpg" % i), quality=88)
        per.append(row)
        keep = ~cam_seen & np.isfinite(ms) & (ms > 0.3) & (ms < 4.5) & ~edges(ms)
        if n % a.fill_every == 0 and keep.any():
            fd = np.where(keep, ms, 0).astype(np.float32)
            fills.append((fd, np.ascontiguousarray(rgb), intr_f, Tc))
        if i in show:
            err = np.where(cam > 0, np.abs(ms - cam), 0)
            panel = np.concatenate([np.concatenate([rgb, colourise(cam)], 1),
                                    np.concatenate([colourise(ms), colourise(np.where(keep, ms, 0))], 1)], 0)
            Image.fromarray(panel).save(os.path.join(a.out, "frames", "%06d.jpg" % i), quality=88)
            Image.fromarray(colourise(err, 0, 0.2)).save(os.path.join(a.out, "frames", "%06d_err.jpg" % i), quality=88)
        if n % 25 == 0:
            print("[%5.0fs] depth %d/%d, %.2fs each" % (time.time() - T0, n, len(ids), np.mean(infer_s)), flush=True)
    res["infer_s_median"] = round(float(np.median(infer_s)), 3)
    res["gpu_peak_gb"] = round(torch.cuda.max_memory_allocated() / 1e9, 2)
    del model
    torch.cuda.empty_cache()

    good = [r for r in per if "scaled" in r]
    sc = np.array([r["scale"] for r in good])

    def pooled(key, sub=None):
        rows = [(r[key][sub] if sub else r[key]) for r in good if key in r]
        rows = [x for x in rows if x and x["n"]]
        w = np.array([x["n"] for x in rows], float)
        return {k: round(float(np.average([x[k] for x in rows], weights=w)), 2) for k in ("median_cm", "p90_cm", "median_rel_pct")} if rows else None
    res["frames"] = len(ids)
    res["frames_compared"] = len(good)
    res["scale"] = {"median": round(float(np.median(sc)), 4), "p10": round(float(np.percentile(sc, 10)), 4),
                    "p90": round(float(np.percentile(sc, 90)), 4)}
    res["vs_camera_raw"] = pooled("raw")
    res["vs_camera_scaled"] = pooled("scaled")
    res["holes_vs_surface"] = {k: pooled("holes", k) for k in ("all", "floor_ceiling", "other")}
    res["holes_px_pct_median"] = round(float(np.median([r["holes"]["px_pct"] for r in good if "holes" in r])), 1)
    res["vs_model_scaled"] = pooled("vs_model_scaled")
    s2 = np.array([r["scale_vs_model"] for r in good if "scale_vs_model" in r])
    res["scale_vs_model"] = {"median": round(float(np.median(s2)), 4), "p10": round(float(np.percentile(s2, 10)), 4),
                             "p90": round(float(np.percentile(s2, 90)), 4)}
    res["gap_px_pct_median"] = round(float(np.median([r["gap_px_pct"] for r in good if "gap_px_pct" in r])), 1)

    # 3. four models, the builder's way
    res["models"] = {}
    only = os.environ.get("SPIKE_ONLY", "").split(",") if os.environ.get("SPIKE_ONLY") else None
    for name, f, pt in (("camera", None, False), ("camera_patches", None, True),
                        ("camera_model", fills, False), ("camera_model_patches", fills, True),
                        ("camera_model_gaps", fills_gaps, False), ("camera_model_gaps_patches", fills_gaps, True)):
        if only and name not in only:
            continue
        t = time.time()
        mesh = make(R, poses, ids, voxel, up, f, pt)
        facts = model_facts(mesh, up)
        facts["seconds"] = round(time.time() - t, 1)
        res["models"][name] = facts
        print(name, facts, flush=True)
        V, _ = g.upright(np.asarray(mesh.vertices), up)
        mesh.vertices = o3d.utility.Vector3dVector(V.astype(np.float64))
        if len(mesh.triangles) > 400_000:
            mesh = mesh.simplify_quadric_decimation(400_000)
        o3d.io.write_triangle_mesh(os.path.join(a.out, name + ".ply"), mesh)
    res["per_frame"] = per
    res["seconds"] = round(time.time() - T0, 1)
    json.dump(res, open(os.path.join(a.out, "result.json"), "w"), indent=1)
    print(json.dumps({k: v for k, v in res.items() if k not in ("per_frame", "builder")}, indent=1))


if __name__ == "__main__":
    main()
