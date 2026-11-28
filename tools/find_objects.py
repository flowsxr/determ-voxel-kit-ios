#!/usr/bin/env python3
"""Find the objects in a recording and measure each one in 3D.

    .venv/bin/python tools/find_objects.py [recordings/rec_XXXX] [--stills 120]

Needs <recording>/poses.npz (python3 tools/build_dataset.py makes it). For each sharp still it outlines the
objects (YOLO segmentation), takes the depth points that fall inside each outline, and places them in the
room with that frame's camera pose. Sightings of the same thing from different frames are merged, and each
object gets an upright box with real dimensions. Writes <recording>/objects/:
    objects.json   one entry per object: label, size (m), centre, heading, how often it was seen
    crops/*.jpg    the clearest picture of each object (input for making a 3D model of it later)
    plan.png       top-down plan of the room with the boxes
"""
import argparse
import glob
import json
import os
import zlib

import cv2
import numpy as np

SKIP = {"person"}
LABELS = ["bed", "office chair", "chair", "stool", "sofa", "desk", "table", "nightstand", "wardrobe", "cabinet", "drawer unit",
          "shelf", "bookshelf", "computer monitor", "television", "laptop", "keyboard", "potted plant", "lamp", "ceiling fan",
          "standing fan", "poster", "picture frame", "mirror", "door", "window", "curtain", "air conditioner", "pillow",
          "backpack", "bag", "shoes", "box", "bottle", "cup", "rug"]
VOX = 0.05          # metres: grid used to compare and merge sightings


def keys(P):
    q = np.floor(P / VOX).astype(np.int64) + (1 << 20)
    return q[:, 0] | (q[:, 1] << 21) | (q[:, 2] << 42)


def unkeys(k):
    m = (1 << 21) - 1
    return (np.stack([k & m, (k >> 21) & m, (k >> 42) & m], 1) - (1 << 20) + 0.5) * VOX


def largest_cluster(P):
    """Points of the biggest connected blob on the VOX grid (drops stray bits of background)."""
    q = np.floor(P / VOX).astype(np.int64)
    q -= q.min(0)
    grid = np.zeros(q.max(0) + 3, np.uint8)
    grid[q[:, 0] + 1, q[:, 1] + 1, q[:, 2] + 1] = 1
    from scipy import ndimage
    lab, n = ndimage.label(grid, np.ones((3, 3, 3)))
    if n <= 1:
        return np.ones(len(P), bool)
    l = lab[q[:, 0] + 1, q[:, 1] + 1, q[:, 2] + 1]
    return l == np.bincount(l).argmax()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("rec", nargs="?", help="recording folder (default: newest in ./recordings)")
    ap.add_argument("--stills", type=int, default=120, help="how many stills to look at")
    ap.add_argument("--model", default="yoloe-11l-seg.pt", help="yoloe-*: any labels (see LABELS); yolo11x-seg.pt: 80 fixed categories")
    ap.add_argument("--conf", type=float, default=0.3)
    a = ap.parse_args()
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    rec = a.rec or max(glob.glob(os.path.join(here, "recordings", "rec_*")), key=os.path.getmtime, default=None)
    if not rec or not os.path.exists(os.path.join(rec, "poses.npz")):
        raise SystemExit("no recording with poses.npz found; run: python3 tools/build_dataset.py")
    out = os.path.join(rec, "objects")
    os.makedirs(os.path.join(out, "crops"), exist_ok=True)
    for old in glob.glob(os.path.join(out, "crops", "*.*")):
        os.remove(old)

    refined = os.path.join(rec, "recon", "poses.npz")                 # camera path tightened by reconstruct.py, if it has run
    z = np.load(refined if os.path.exists(refined) else os.path.join(rec, "poses.npz"))
    pose = dict(zip(z["ids"].tolist(), z["T"]))
    sharp = dict(zip(z["still_ids"].tolist(), z["sharp"].tolist()))
    down = z["down"] / np.linalg.norm(z["down"])
    cal = json.load(open(os.path.join(rec, "calib.json")))
    Kc, Dc = np.array(cal["color"]["K"]), np.array(cal["color"]["dist_opencv_k1k2p1p2k3k4k5k6"])
    Kd, Dd = np.array(cal["depth"]["K"]), np.array(cal["depth"]["dist_opencv_k1k2p1p2k3k4k5k6"])
    R, t = np.array(cal["depth_to_color"]["R"]), np.array(cal["depth_to_color"]["T_mm"]) / 1000.0
    dw, dh, cw, ch = cal["depth"]["w"], cal["depth"]["h"], cal["color"]["w"], cal["color"]["h"]
    u, v = np.meshgrid(np.arange(dw), np.arange(dh))
    rays = cv2.undistortPoints(np.stack([u, v], -1).reshape(-1, 1, 2).astype(np.float64), Kd, Dd).reshape(-1, 2)
    rows = {}
    for line in open(os.path.join(rec, "frames.csv")).read().split()[1:]:
        p = list(map(int, line.split(",")))
        rows[p[0]] = (p[2], p[3])
    blob = open(os.path.join(rec, "depth.bin"), "rb").read()

    ids = np.array(sorted(i for i in sharp if i in pose))
    pick = [int(max(g, key=lambda i: sharp[i])) for g in np.array_split(ids, min(a.stills, len(ids)))]
    if "yoloe" in a.model:
        from ultralytics import YOLOE
        model = YOLOE(a.model)
        model.set_classes(LABELS, model.get_text_pe(LABELS))
    else:
        from ultralytics import YOLO
        model = YOLO(a.model)
    objects = []                                   # each: votes {label: n}, vox {key: sightings}, seen, best (score, crop)
    for n, idx in enumerate(pick):
        img = cv2.imread(os.path.join(rec, "color", "%06d.jpg" % idx))
        T = pose[idx]
        dcam = R @ (T[:3, :3].T @ down)                               # gravity in this still's camera axes
        turns = int(round(np.arctan2(-dcam[0], dcam[1]) / (np.pi / 2))) % 4
        up_img = np.ascontiguousarray(np.rot90(img, turns))           # detector sees the picture the right way up
        res = model.predict(up_img, conf=a.conf, retina_masks=True, verbose=False, imgsz=1280)[0]
        if res.masks is None:
            continue
        off, ln = rows[idx]
        d = np.frombuffer(zlib.decompress(blob[off:off + ln]), "<u2").reshape(dh, dw).astype(np.float32)
        jump = np.zeros_like(d)                                       # depth edges are unreliable: leave them out
        jump[:, 1:] = np.abs(d[:, 1:] - d[:, :-1])
        jump[1:, :] = np.maximum(jump[1:, :], np.abs(d[1:, :] - d[:-1, :]))
        ok = ((d > 0) & (d < 6000) & (jump < 0.03 * d + 10)).reshape(-1)
        zz = d.reshape(-1)[ok] / 1000.0
        Pd = np.stack([rays[ok, 0] * zz, rays[ok, 1] * zz, zz], 1)
        uv, _ = cv2.projectPoints(Pd @ R.T + t, np.zeros(3), np.zeros(3), Kc, Dc)
        uv = np.round(uv.reshape(-1, 2)).astype(int)
        inside = (uv[:, 0] >= 0) & (uv[:, 0] < cw) & (uv[:, 1] >= 0) & (uv[:, 1] < ch)
        Pw = Pd @ T[:3, :3].T + T[:3, 3]
        for m, cls, conf, box in zip(res.masks.data.cpu().numpy(), res.boxes.cls.tolist(), res.boxes.conf.tolist(), res.boxes.xyxy.tolist()):
            label = model.names[int(cls)]
            if label in SKIP:
                continue
            mask = np.rot90(m.astype(np.uint8), -turns)               # back to the camera's own orientation
            mask = cv2.erode(mask, np.ones((7, 7), np.uint8) if cw < 2000 else np.ones((21, 21), np.uint8))
            sel = inside.copy()
            sel[inside] = mask[uv[inside, 1], uv[inside, 0]] > 0
            if sel.sum() < 150:
                continue
            P = Pw[sel]
            P = P[largest_cluster(P)]
            k = np.unique(keys(P))
            if len(k) < 20:
                continue
            best, best_ov = None, 0.2
            for o in objects:
                ov = np.isin(k, o["k"]).sum() / min(len(k), len(o["k"]))
                if ov > best_ov:
                    best, best_ov = o, ov
            x0, y0, x1, y1 = (int(c) for c in box)
            hh, ww = up_img.shape[:2]
            edge = 0.01 * max(hh, ww)                                 # a view that cuts the object off at the picture edge is a poor one
            cut = sum([x0 < edge, y0 < edge, x1 > ww - edge, y1 > hh - edge])
            score = conf * (x1 - x0) * (y1 - y0) * min(sharp[idx], 150) * (0.15 ** cut)
            pad = int(0.08 * max(x1 - x0, y1 - y0))
            ys, xs = slice(max(0, y0 - pad), y1 + pad), slice(max(0, x0 - pad), x1 + pad)
            crop = (up_img[ys, xs], (m[ys, xs] > 0.5).astype(np.uint8) * 255, idx, (T[:3, 3] - T[:3, :3] @ R.T @ t).tolist())
            if best is None:
                objects.append({"votes": {label: conf}, "k": k, "cnt": np.ones(len(k), int), "seen": 1, "best": (score, crop)})
            else:
                best["votes"][label] = best["votes"].get(label, 0) + conf
                allk = np.union1d(best["k"], k)
                cnt = np.zeros(len(allk), int)
                cnt[np.searchsorted(allk, best["k"])] += best["cnt"]
                cnt[np.searchsorted(allk, k)] += 1
                best["k"], best["cnt"], best["seen"] = allk, cnt, best["seen"] + 1
                if score > best["best"][0]:
                    best["best"] = (score, crop)
        if n % 20 == 0:
            print(f"still {n + 1}/{len(pick)}: {len(objects)} candidate objects", flush=True)

    # ---- the same thing found under two names, or in two halves: merge whatever overlaps ----
    merged = True
    while merged:
        merged = False
        for i in range(len(objects)):
            for j in range(i + 1, len(objects)):
                A, B = objects[i], objects[j]
                if np.isin(A["k"], B["k"]).sum() / min(len(A["k"]), len(B["k"])) > 0.3:
                    allk = np.union1d(A["k"], B["k"])
                    cnt = np.zeros(len(allk), int)
                    cnt[np.searchsorted(allk, A["k"])] += A["cnt"]
                    cnt[np.searchsorted(allk, B["k"])] += B["cnt"]
                    for lab, vote in B["votes"].items():
                        A["votes"][lab] = A["votes"].get(lab, 0) + vote
                    A.update(k=allk, cnt=cnt, seen=A["seen"] + B["seen"], best=max(A["best"], B["best"], key=lambda b: b[0]))
                    del objects[j]
                    merged = True
                    break
            if merged:
                break

    # ---- boxes: upright (aligned with gravity), turned to fit the footprint ----
    upv = -down
    a1 = np.cross(upv, [0.0, 0.0, 1.0])
    a1 /= np.linalg.norm(a1)
    a2 = np.cross(upv, a1)                                             # a1, a2 span the floor plane
    scene = None
    ply = os.path.join(rec, "ns", "points.ply")
    if os.path.exists(ply):
        raw = open(ply, "rb").read()
        scene = np.frombuffer(raw[raw.index(b"end_header\n") + 11:], [("p", "<f4", 3), ("c", "u1", 3)])["p"].astype(np.float64)
    floor = float(np.percentile(scene @ upv, 0.5)) if scene is not None else None
    result = []
    for o in sorted(objects, key=lambda o: -o["seen"]):
        if o["seen"] < 3:
            continue
        P = unkeys(o["k"][o["cnt"] >= max(2, 0.15 * o["seen"])])
        if len(P) < 30:
            continue
        P = P[largest_cluster(P)]
        h = P @ upv
        (cx, cy), (w, dpt), ang = cv2.minAreaRect(np.stack([P @ a1, P @ a2], 1).astype(np.float32))
        lo, hi = np.percentile(h, [1, 99])
        centre = cx * a1 + cy * a2 + (lo + hi) / 2 * upv
        label = max(o["votes"], key=o["votes"].get)
        name = "%02d_%s" % (len(result), label.replace(" ", "_"))
        os.makedirs(os.path.join(out, "points"), exist_ok=True)
        np.save(os.path.join(out, "points", name + ".npy"), P.astype(np.float32))       # the measured surface of this object
        pic, alpha, view_idx, view_cam = o["best"][1]
        cv2.imwrite(os.path.join(out, "crops", name + ".jpg"), pic, [cv2.IMWRITE_JPEG_QUALITY, 95])
        cv2.imwrite(os.path.join(out, "crops", name + ".png"), np.dstack([pic, alpha]))       # cut-out, for making a 3D model
        result.append({"id": name, "label": label, "seen_in_stills": o["seen"],
                       "size_m": {"width": round(float(max(w, dpt)) + VOX, 2), "depth": round(float(min(w, dpt)) + VOX, 2), "height": round(float(hi - lo) + VOX, 2)},
                       "bottom_above_floor_m": None if floor is None else round(float(lo - floor), 2),
                       "centre": [round(float(c), 3) for c in centre], "heading_deg": round(float(ang), 1),
                       "best_view": {"still": int(view_idx), "camera_position": [round(float(c), 3) for c in view_cam]},
                       "plan": {"cx": float(cx), "cy": float(cy), "w": float(w), "d": float(dpt), "ang": float(ang)},
                       "other_guesses": {k: round(v, 1) for k, v in o["votes"].items() if k != label}})
    json.dump({"up": upv.tolist(), "floor_axes": [a1.tolist(), a2.tolist()], "floor_height": floor, "objects": result},
              open(os.path.join(out, "objects.json"), "w"), indent=1)

    # ---- plan drawing ----
    if scene is not None:
        xy = np.stack([scene @ a1, scene @ a2], 1)
        lo2, hi2 = xy.min(0) - 0.3, xy.max(0) + 0.3
        s = 1100 / max(hi2 - lo2)
        px = lambda p: ((np.asarray(p) - lo2) * s).astype(int)
        canvas = np.full((int((hi2[1] - lo2[1]) * s), int((hi2[0] - lo2[0]) * s), 3), 255, np.uint8)
        hh = scene @ upv
        wallish = hh > floor + 0.3                                    # skip the floor so walls and furniture stand out
        q = px(xy[wallish])
        np.subtract.at(canvas, (q[:, 1], q[:, 0]), 12)
        canvas = np.clip(canvas, 60, 255).astype(np.uint8)
        for i, r in enumerate(result):
            p = r["plan"]
            corners = cv2.boxPoints(((p["cx"], p["cy"]), (p["w"], p["d"]), p["ang"]))
            cv2.polylines(canvas, [px(corners).reshape(-1, 1, 2)], True, (40, 90, 220), 2)
            c = px([p["cx"], p["cy"]])
            text = f'{r["label"]} {r["size_m"]["width"]}x{r["size_m"]["depth"]}x{r["size_m"]["height"]}'
            cv2.putText(canvas, text, (int(c[0]) - 60, int(c[1])), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 4)
            cv2.putText(canvas, text, (int(c[0]) - 60, int(c[1])), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (20, 40, 160), 1)
        m0 = px([lo2[0] + 0.2, hi2[1] - 0.15])
        cv2.line(canvas, tuple(int(c) for c in m0), (int(m0[0] + s), int(m0[1])), (0, 0, 0), 3)
        cv2.putText(canvas, "1 m", (int(m0[0]), int(m0[1]) - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 2)
        cv2.imwrite(os.path.join(out, "plan.png"), canvas)
    for r in result:
        r.pop("plan")
        print(f'{r["id"]:<22} seen {r["seen_in_stills"]:>3}x  {r["size_m"]["width"]} x {r["size_m"]["depth"]} x {r["size_m"]["height"]} m'
              f'  bottom {r["bottom_above_floor_m"]} m above floor  {r["other_guesses"] or ""}')
    print(f"{len(result)} objects written to {out}")
