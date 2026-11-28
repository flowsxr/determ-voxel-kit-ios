#!/usr/bin/env python3
"""Pick the sharpest frames from a recording and undistort them, ready for cloud reconstruction.

    python3 tools/prep_recording.py [recordings/rec_XXXX] [--frames 450]

With no folder it takes the newest recording. Writes <recording>/prep/images/*.jpg (lens distortion
removed, so they follow a plain pinhole camera) and <recording>/prep/camera.json with that camera.
"""
import argparse
import glob
import json
import os

import cv2
import numpy as np

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("rec", nargs="?", help="recording folder (default: newest in ./recordings)")
    ap.add_argument("--frames", type=int, default=450, help="how many frames to keep")
    a = ap.parse_args()
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    rec = a.rec or max(glob.glob(os.path.join(here, "recordings", "rec_*")), key=os.path.getmtime, default=None)
    if not rec:
        raise SystemExit("no recording found in ./recordings")
    cal = json.load(open(os.path.join(rec, "calib.json")))["color"]
    K, D, size = np.array(cal["K"]), np.array(cal["dist_opencv_k1k2p1p2k3k4k5k6"]), (cal["w"], cal["h"])
    newK, _ = cv2.getOptimalNewCameraMatrix(K, D, size, 0)            # 0: crop so no black border remains
    m1, m2 = cv2.initUndistortRectifyMap(K, D, None, newK, size, cv2.CV_16SC2)

    files = sorted(glob.glob(os.path.join(rec, "color", "*.jpg")))
    out = os.path.join(rec, "prep", "images")
    os.makedirs(out, exist_ok=True)
    for old in glob.glob(os.path.join(out, "*.jpg")):
        os.remove(old)
    kept = 0
    for group in np.array_split(np.arange(len(files)), min(a.frames, len(files))):
        best, best_score = None, -1.0
        for i in group:                                               # sharpest frame of each short stretch
            g = cv2.imread(files[i], cv2.IMREAD_REDUCED_GRAYSCALE_2)
            score = cv2.Laplacian(g, cv2.CV_64F).var() if g is not None else -1.0
            if score > best_score:
                best, best_score = i, score
        img = cv2.remap(cv2.imread(files[best]), m1, m2, cv2.INTER_LINEAR)
        cv2.imwrite(os.path.join(out, os.path.basename(files[best])), img, [cv2.IMWRITE_JPEG_QUALITY, 95])
        kept += 1
    json.dump({"w": size[0], "h": size[1], "fx": newK[0, 0], "fy": newK[1, 1], "cx": newK[0, 2], "cy": newK[1, 2]},
              open(os.path.join(rec, "prep", "camera.json"), "w"), indent=1)
    print(f"kept {kept} of {len(files)} frames in {out}")
