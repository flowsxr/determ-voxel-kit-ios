#!/usr/bin/env python3
"""Live RGB / depth / voxel viewer for a Determ Voxel dev kit, for macOS (no Flowbit Capture needed).

    python3 tools/voxel_viewer.py [--host 192.168.2.2] [--port 8765] [--voxel 0.02] [--source direct|flowbit]

Then open http://127.0.0.1:8765

How the kit streams (worked out from the device, not from vendor docs):
  * rtsp://<kit>:8554/RGBD is one H.265 1280x720 30 fps colour track.
  * Every frame carries an SEI "user data unregistered" block:
        byte 0      flag (1)
        bytes 1-8   capture time, microseconds since the Unix epoch, little endian
        bytes 9-    320x288 depth, RVL compressed (Wilson 2017), stored as (millimetres - 4095);
                    -4095 therefore means "no measurement".
  * The kit computes no voxels itself. The voxel view here is built on this Mac from depth + colour.
  * "Start room scan" tracks the camera from depth (ICP against key frames) with colour features as the fallback
    and for recovery (no IMU is exposed by the kit) and fuses
    frames into one world-space voxel map; "Save .ply" writes it to ./scans/.

Requires: ffmpeg on PATH, numpy, opencv-python.
"""
import argparse
import atexit
import json
import math
import os
import signal
import socket
import struct
import subprocess
import tempfile
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import cv2
import numpy as np

W, H = 1280, 720          # colour
DW, DH = 320, 288         # depth
INVALID = -4095

# Calibration of this unit (Orbbec Femto Bolt CL8M84100HE), copied from the kit's start-up log:
#   ~/determ_flowbit_client_1.5.0/cache/logs/determ_system_log_<date>.log
K_COLOR = np.array([[746.2751, 0, 627.2883], [0, 745.9897, 360.25247], [0, 0, 1]])
K_DEPTH = np.array([[252.46674, 0, 165.38333], [0, 252.43256, 156.72627], [0, 0, 1]])
# log order is k1 k2 k3 k4 k5 k6 p1 p2; OpenCV wants k1 k2 p1 p2 k3 k4 k5 k6
D_COLOR = np.array([0.07592104, -0.10742396, 4.677815e-05, 0.00015208931, 0.044837434, 0, 0, 0])
D_DEPTH = np.array([19.410696, 10.037543, 1.4503066e-05, 3.4052766e-05, 0.37650496, 19.713663, 16.610044, 2.3444896])
R_D2C = np.array([[0.9946591, 0.005539599, 0.001128324],
                  [-0.0056264685, 0.99464417, 0.10320536],
                  [-0.0005505645, -0.10321006, 0.9946594]])
T_D2C = np.array([-32.98061, -0.7679476, 2.2691324])  # millimetres

_u, _v = np.meshgrid(np.arange(DW), np.arange(DH))
RAYS = cv2.undistortPoints(
    np.stack([_u, _v], -1).reshape(-1, 1, 2).astype(np.float64), K_DEPTH, D_DEPTH
).reshape(-1, 2)  # normalised x/z, y/z for every depth pixel


def rvl_decode(buf, npix=DW * DH):
    """RVL: 4-bit nibbles (3 data bits + continuation), runs of zeros / non-zeros, zig-zag deltas."""
    buf = buf + b"\0" * (-len(buf) % 4)
    words = np.frombuffer(buf, "<u4")
    nib = ((words[:, None] >> np.arange(28, -1, -4, dtype=np.uint32)) & 0xF).astype(np.int64).ravel()
    term = (nib & 8) == 0
    ends = np.flatnonzero(term)
    nib, term = nib[: ends[-1] + 1], term[: ends[-1] + 1]
    starts = np.r_[0, ends[:-1] + 1]
    gid = np.cumsum(np.r_[0, term[:-1]])
    shift = 3 * (np.arange(len(nib)) - starts[gid])
    tok = np.add.reduceat((nib & 7) << shift, starts)
    deltas = np.zeros(npix, np.int64)
    mask = np.zeros(npix, bool)
    i = k = 0
    while k < npix and i + 1 < len(tok):
        k += int(tok[i])
        nz = int(tok[i + 1])
        d = tok[i + 2: i + 2 + nz]
        deltas[k: k + len(d)] = (d >> 1) ^ -(d & 1)
        mask[k: k + len(d)] = True
        k += nz
        i += 2 + nz
    out = np.cumsum(deltas)
    out[~mask] = INVALID
    return out.reshape(DH, DW)


class Stream:
    """Pulls the RTSP stream, splits depth out of the SEI blocks and decodes colour with a second ffmpeg."""

    def __init__(self, url):
        self.url = url
        self.lock = threading.Lock()
        self.depth_payloads = {}      # frame index -> (timestamp_us, rvl bytes)
        self.latest = None            # (index, bgr, timestamp_us, rvl bytes)
        self.frames = 0
        self.fps = 0.0
        self.error = None
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            try:
                self._session()
            except Exception as e:  # reconnect on any stream failure
                self.error = repr(e)
            time.sleep(2)

    def _session(self):
        src = subprocess.Popen(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-rtsp_transport", "tcp", "-i", self.url,
             "-c", "copy", "-bsf:v", "hevc_mp4toannexb", "-f", "hevc", "-"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        dec = subprocess.Popen(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "hevc", "-i", "-",
             "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        with self.lock:
            self.depth_payloads.clear()
        t = threading.Thread(target=self._read_frames, args=(dec,), daemon=True)
        t.start()
        try:
            self._parse(src, dec)
        finally:
            for p in (src, dec):
                p.kill()
            t.join(timeout=2)

    def _parse(self, src, dec):
        buf = bytearray()
        started = False
        index = 0
        pending = None
        while True:
            chunk = src.stdout.read(65536)
            if not chunk:
                raise IOError("RTSP stream ended")
            buf += chunk
            pos = []
            j = buf.find(b"\x00\x00\x01")
            while j != -1:
                pos.append(j)
                j = buf.find(b"\x00\x00\x01", j + 3)
            for a, b in zip(pos, pos[1:]):
                nal = bytes(buf[a + 3: b])
                ntype = (nal[0] >> 1) & 0x3F
                if not started:
                    if ntype != 32:      # wait for a parameter set so the decoder starts on a key frame
                        continue
                    started = True
                if ntype == 39:
                    pending = self._sei(nal)
                elif ntype < 32 and nal[2] & 0x80:   # first slice of a picture
                    if pending:
                        with self.lock:
                            self.depth_payloads[index] = pending
                            for old in [k for k in self.depth_payloads if k < index - 120]:
                                del self.depth_payloads[old]
                    pending = None
                    index += 1
                if ntype != 39:          # the decoder has no use for the depth blocks
                    dec.stdin.write(b"\x00\x00\x00\x01" + nal)
            if pos:
                del buf[: pos[-1]]
            dec.stdin.flush()

    @staticmethod
    def _sei(nal):
        r = nal[2:].rstrip(b"\x00").replace(b"\x00\x00\x03", b"\x00\x00")
        j = ptype = 0
        while r[j] == 0xFF:
            ptype += 255
            j += 1
        ptype += r[j]
        j += 1
        size = 0
        while r[j] == 0xFF:
            size += 255
            j += 1
        size += r[j]
        j += 1
        body = r[j: j + size]
        if ptype != 5 or len(body) < 16:
            return None
        return struct.unpack("<Q", body[1:9])[0], body[9:]

    def _read_frames(self, dec):
        n = 0
        t0, n0 = time.time(), 0
        size = W * H * 3
        while True:
            raw = dec.stdout.read(size)
            if len(raw) < size:
                return
            with self.lock:
                dp = self.depth_payloads.get(n)
            if dp:
                self.latest = (n, np.frombuffer(raw, np.uint8).reshape(H, W, 3), dp[0], dp[1])
            n += 1
            self.frames = n
            self.error = None
            if time.time() - t0 >= 2:
                self.fps = (n - n0) / (time.time() - t0)
                t0, n0 = time.time(), n


cv2.ocl.setUseOpenCL(False)   # the CPU path is faster than OpenCL for images this small

# Pinhole (undistorted) version of the depth image, used only for camera tracking.
UND1, UND2 = cv2.initUndistortRectifyMap(K_DEPTH, D_DEPTH, None, K_DEPTH, (DW, DH), cv2.CV_32FC1)
FX, FY, CX, CY = K_DEPTH[0, 0], K_DEPTH[1, 1], K_DEPTH[0, 2], K_DEPTH[1, 2]
KEY_OFF = 1 << 20


_gu, _gv = np.meshgrid(np.arange(DW, dtype=np.float32), np.arange(DH, dtype=np.float32))
XG, YG = (_gu - CX) / FX, (_gv - CY) / FY


def prepare(d):
    """Pinhole depth (m) -> smoothed depth, vertex map, normal map, validity mask."""
    d = cv2.medianBlur(d, 5)
    V = np.dstack([XG * d, YG * d, d])
    N = np.zeros_like(V)
    dx = V[1:-1, 2:] - V[1:-1, :-2]
    dy = V[2:, 1:-1] - V[:-2, 1:-1]
    n = np.cross(dx, dy)
    ln = np.linalg.norm(n, axis=2)
    z = d[1:-1, 1:-1]
    ok = (z > 0) & (d[1:-1, 2:] > 0) & (d[1:-1, :-2] > 0) & (d[2:, 1:-1] > 0) & (d[:-2, 1:-1] > 0) & (ln > 0)
    ok &= (np.abs(dx[..., 2]) < 0.08 * z + 0.02) & (np.abs(dy[..., 2]) < 0.08 * z + 0.02)   # skip depth edges
    N[1:-1, 1:-1][ok] = n[ok] / ln[ok][:, None]
    valid = np.zeros(d.shape, bool)
    valid[1:-1, 1:-1] = ok
    return d, V, N, valid


def icp(cur, ref, T0, levels=((4, 6), (2, 6))):
    """Point-to-plane ICP with projective association, coarse to fine.
    Returns (T mapping current-camera coordinates into the reference camera, quality info)."""
    _, Vc, _, validc = cur
    _, Vr, Nr, validr = ref
    T = T0.copy()
    info = {"ok": False, "inliers": 0.0, "rms": 0.0, "min_eig": 0.0}
    for li, (s, iters) in enumerate(levels):
        m = validc[::s, ::s]
        P = Vc[::s, ::s][m].astype(np.float64)
        if len(P) < 300:
            return T, info
        thr = 0.12 if li == 0 else 0.06
        for _ in range(iters):
            Q = P @ T[:3, :3].T + T[:3, 3]
            zq = np.maximum(Q[:, 2], 1e-3)
            u = np.rint(Q[:, 0] / zq * FX + CX).astype(np.int32)
            v = np.rint(Q[:, 1] / zq * FY + CY).astype(np.int32)
            ins = (u >= 0) & (u < DW) & (v >= 0) & (v < DH) & (Q[:, 2] > 0.1)
            u, v, Qi = u[ins], v[ins], Q[ins]
            diff = Qi - Vr[v, u]
            ok = validr[v, u] & (np.einsum("ij,ij->i", diff, diff) < thr * thr)
            n, Qi, diff = Nr[v, u][ok].astype(np.float64), Qi[ok], diff[ok]
            if len(Qi) < 300:
                return T, {"ok": False, "inliers": 0.0, "rms": 0.0, "min_eig": 0.0}
            r = np.einsum("ij,ij->i", n, diff)
            w = np.minimum(1.0, 0.01 / np.maximum(np.abs(r), 1e-9))        # Huber, 1 cm
            J = np.hstack([np.cross(Qi, n), n])
            Jw = J * w[:, None]
            Hm = Jw.T @ J
            # Damping: where the scene gives no information (sliding along a flat wall, say) the step
            # stays near zero, so the pose keeps its prediction in that direction instead of wandering.
            xi = np.linalg.solve(Hm + (0.02 * w.sum() + 1e-6) * np.eye(6), -Jw.T @ r)
            dT = np.eye(4)
            dT[:3, :3] = cv2.Rodrigues(xi[:3])[0]
            dT[:3, 3] = xi[3:]
            T = dT @ T
            if np.linalg.norm(xi) < 2e-5:
                break
        info = {"ok": True, "inliers": len(Qi) / max(len(P), 1),
                "rms": float(np.sqrt(np.mean(np.minimum(r * r, 1e-4)))),
                # smallest eigenvalue of the translation block: near 0 when the view is one flat surface
                "min_eig": float(np.linalg.eigvalsh(Hm[3:, 3:] / w.sum())[0])}
    return T, info


D2C = np.eye(4)                      # depth camera -> colour camera, metres
D2C[:3, :3], D2C[:3, 3] = R_D2C, T_D2C / 1000.0
C2D = np.linalg.inv(D2C)
ORB = cv2.ORB_create(900)
BF = cv2.BFMatcher(cv2.NORM_HAMMING)


def features(bgr, uv, P):
    """ORB corners in the colour image that have a depth reading: (pixel xy, 3D point in the depth camera, descriptor)."""
    gray = cv2.cvtColor(cv2.resize(bgr, (W // 2, H // 2), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    kps, des = ORB.detectAndCompute(gray, None)
    if des is None or len(kps) < 30:
        return None
    grid = np.full((H // 4, W // 4), -1, np.int32)        # colour pixel / 4 -> index of the depth point seen there
    ok = (uv[:, 0] >= 0) & (uv[:, 0] < W) & (uv[:, 1] >= 0) & (uv[:, 1] < H)
    idx = np.flatnonzero(ok)
    grid[uv[idx, 1] // 4, uv[idx, 0] // 4] = idx
    xy = np.array([k.pt for k in kps], np.float32) * 2.0
    hit = grid[np.clip(xy[:, 1].astype(int) // 4, 0, H // 4 - 1), np.clip(xy[:, 0].astype(int) // 4, 0, W // 4 - 1)]
    m = hit >= 0
    if m.sum() < 30:
        return None
    return xy[m], P[hit[m]].astype(np.float32), des[m]


def pnp(cur, ref):
    """Pose from colour features: returns T mapping current-depth-camera coords into the reference depth camera."""
    if cur is None or ref is None:
        return None, 0
    pairs = BF.knnMatch(ref[2], cur[2], k=2)
    good = [a for a, b in (p for p in pairs if len(p) == 2) if a.distance < 0.75 * b.distance]
    if len(good) < 25:
        return None, len(good)
    obj = ref[1][[g.queryIdx for g in good]]
    img = cur[0][[g.trainIdx for g in good]]
    ok, rvec, tvec, inl = cv2.solvePnPRansac(obj, img, K_COLOR, D_COLOR, reprojectionError=4.0, iterationsCount=150)
    if not ok or inl is None or len(inl) < 20:
        return None, 0 if inl is None else len(inl)
    M = np.eye(4)                    # reference depth camera -> current colour camera
    M[:3, :3], M[:3, 3] = cv2.Rodrigues(rvec)[0], tvec.ravel()
    rel = np.linalg.inv(C2D @ M)     # current depth camera -> reference depth camera
    if np.linalg.norm(rel[:3, 3]) > 2.0:
        return None, len(inl)
    return rel, len(inl)


def rigid(T):
    """Snap the rotation part back to an exact rotation. Chaining thousands of small steps (and the gyro
    hint, which passes through rounded calibration matrices) otherwise lets it shrink and skew."""
    u, _, vt = np.linalg.svd(T[:3, :3])
    T = T.copy()
    T[:3, :3] = u @ np.diag([1.0, 1.0, np.linalg.det(u @ vt)]) @ vt
    return T


class Tracker:
    """Camera pose. Fast path: depth ICP against the last key frame, starting from a prediction (the gyro's
    rotation when the IMU is live). If that fails it tries colour features, which must then be confirmed
    by depth. When tracking is lost it searches earlier key frames by colour features to pick up again."""

    KF_DIST, KF_ANGLE, KEEP_MAPS = 0.10, np.radians(8), 12

    def __init__(self):
        self.reset()

    def reset(self):
        self.kfs = []                   # each: {"maps": prepare() output or None, "T": pose, "feat": features}
        self.T = np.eye(4)              # current camera-to-world pose
        self.T_prev = np.eye(4)
        self.lost = False
        self.new_kf = False
        self.path = 0.0
        self.quality = {}
        self._scan_i = 0

    @property
    def keyframes(self):
        return len(self.kfs)

    @staticmethod
    def _good(info):
        """The depth images agree at this pose. (A flat scene still passes: see the damping note in icp.)"""
        return info["ok"] and info["inliers"] > 0.5 and info["rms"] < 0.008

    def _add_kf(self, cur, T, feat):
        self.kfs.append({"maps": cur, "T": T, "feat": feat})
        if len(self.kfs) > self.KEEP_MAPS:
            self.kfs[-self.KEEP_MAPS - 1]["maps"] = None      # keep features for recovery, drop the big images
        self.new_kf = True

    def _against(self, kf, cur, feat_fn, guesses):
        """Try to place the current frame relative to one key frame. Returns (rel, mode, info) or None."""
        kf_inv = np.linalg.inv(kf["T"])
        if kf["maps"] is not None:
            for g in guesses:
                rel, info = icp(cur, kf["maps"], kf_inv @ g)
                if self._good(info):
                    return rel, "depth" if info["min_eig"] > 0.02 else "depth (flat scene)", info
        # Colour features: only believed when the depth images also agree at that pose, and, while
        # tracking, when it is close to where the camera was expected to be.
        rel, n = pnp(feat_fn(), kf["feat"])
        if rel is None or n < 40:
            return None
        if guesses:
            exp = kf_inv @ guesses[0]
            turn = np.linalg.norm(cv2.Rodrigues(exp[:3, :3].T @ rel[:3, :3])[0])
            if np.linalg.norm(rel[:3, 3] - exp[:3, 3]) > 0.25 or turn > np.radians(12):
                return None
        if kf["maps"] is None:
            return (rel, "colour", {"ok": True, "features": n}) if n >= 80 else None
        rel2, info2 = icp(cur, kf["maps"], rel)
        if self._good(info2) and np.linalg.norm(rel2[:3, 3] - rel[:3, 3]) < 0.08:
            return rel2, "colour+depth", dict(info2, features=n)
        return None

    def track(self, d, feat_fn, hint=None):
        cur = prepare(d)
        self.new_kf = False
        cache = []

        def feats():
            if not cache:
                cache.append(feat_fn())
            return cache[0]

        if not self.kfs:
            self._add_kf(cur, np.eye(4), feats())
            return True
        hit = None
        if not self.lost:
            kf = self.kfs[-1]
            if hint is not None:        # rotation measured by the gyro; position starts from where it was
                g = self.T.copy()
                g[:3, :3] = self.T[:3, :3] @ hint
                guesses = [rigid(g), self.T]
            else:                       # no IMU: assume the last motion continues
                guesses = [self.T @ (np.linalg.inv(self.T_prev) @ self.T), self.T]
            hit = self._against(kf, cur, feats, guesses)
        else:                           # recovery: the latest few key frames plus a rolling sample of older ones
            cand = list(range(max(0, len(self.kfs) - 3), len(self.kfs)))
            older = len(self.kfs) - 3
            for _ in range(min(5, max(older, 0))):
                self._scan_i = (self._scan_i + 1) % older
                cand.append(self._scan_i)
            for i in reversed(cand):
                kf = self.kfs[i]
                hit = self._against(kf, cur, feats, [])
                if hit:
                    break
        if hit is None:
            self.lost = True
            self.quality = {"mode": "lost"}
            return False
        rel, mode, info = hit
        T = rigid(kf["T"] @ rel)
        recovered = self.lost
        self.T_prev = T if recovered else self.T
        self.lost = False
        step = float(np.linalg.norm(T[:3, 3] - self.T[:3, 3]))
        self.path += step if (step > 0.004 and not recovered) else 0.0      # ignore jitter and recovery jumps
        self.T = T
        self.quality = dict(info, mode=mode)
        angle = np.linalg.norm(cv2.Rodrigues(rel[:3, :3])[0])
        if (recovered or kf is not self.kfs[-1] or np.linalg.norm(rel[:3, 3]) > self.KF_DIST or angle > self.KF_ANGLE
                or info.get("inliers", 1.0) < 0.7):
            self._add_kf(cur, T, feats())
        return True


def voxelise(P, colour, size):
    """Points (metres) + RGB -> unique voxel keys, summed colour, point count."""
    idx = np.floor(P / size).astype(np.int64) + KEY_OFF
    key = idx[:, 0] | (idx[:, 1] << 21) | (idx[:, 2] << 42)
    uniq, inv, cnt = np.unique(key, return_inverse=True, return_counts=True)
    csum = np.stack([np.bincount(inv, colour[:, c], len(uniq)) for c in range(3)], 1)
    return uniq, csum, cnt


def key_centres(keys, size):
    m = (1 << 21) - 1
    return (np.stack([keys & m, (keys >> 21) & m, (keys >> 42) & m], 1) - KEY_OFF + 0.5) * size


def rot_z(quarter_turns):
    a = -np.pi / 2 * quarter_turns
    return np.array([[np.cos(a), -np.sin(a), 0], [np.sin(a), np.cos(a), 0], [0, 0, 1]])


def pack(centres, rgb, size, version=0, R=None):
    """Voxel centres + colours for the browser; R optionally rotates them into the display frame."""
    if R is not None and len(centres):
        centres = centres @ R.T
    return (struct.pack("<IfI", len(centres), size, version) + np.asarray(centres, "<f4").tobytes()
            + np.clip(rgb, 0, 255).astype(np.uint8).tobytes())


class VoxelMap:
    """Accumulated world-space voxel grid: sorted keys with running colour sums."""

    def __init__(self, size):
        self.size = size
        self.lock = threading.Lock()
        self.keys = np.zeros(0, np.int64)
        self.csum = np.zeros((0, 3), np.float32)
        self.cnt = np.zeros(0, np.int32)
        self.seen = np.zeros(0, np.int32)       # number of separate frames that hit the voxel
        self.version = 1

    def add(self, keys, csum, cnt):
        with self.lock:
            pos = np.searchsorted(self.keys, keys)
            hit = np.zeros(len(keys), bool)
            inb = pos < len(self.keys)
            hit[inb] = self.keys[pos[inb]] == keys[inb]
            self.csum[pos[hit]] += csum[hit]
            self.cnt[pos[hit]] += cnt[hit]
            self.seen[pos[hit]] += 1
            miss = ~hit
            if miss.any():
                self.keys = np.insert(self.keys, pos[miss], keys[miss])
                self.csum = np.insert(self.csum, pos[miss], csum[miss].astype(np.float32), axis=0)
                self.cnt = np.insert(self.cnt, pos[miss], cnt[miss].astype(np.int32))
                self.seen = np.insert(self.seen, pos[miss], 1)
            self.version += 1

    def solid(self, min_seen=3):
        """Voxels confirmed by several frames (drops one-off noise and things that moved through)."""
        with self.lock:
            m = self.seen >= min_seen
            return key_centres(self.keys[m], self.size), self.csum[m] / self.cnt[m, None], self.version


# ---------------------------------------------------------------------------------------------
# Direct source: our own streamer on the kit (colour + depth + IMU), replacing the Flowbit client
# while it runs. The camera only lets one program open it, so this is the only way to get the IMU
# together with the pictures.
# ---------------------------------------------------------------------------------------------
KIT_USER, KIT_PASSWORD = "determtech", "determtech"          # vendor default login
KIT_DIR = "/home/determtech/determ_flowbit_client_1.5.0"
KIT_IMAGE, KIT_FLOWBIT, KIT_NAME, KIT_PORT = "determtech/determ_flowbit_client:1.5.0", "determ_flowbit_client", "dv_stream", 8555

# Runs on the kit in a throw-away container made from the Flowbit image (it carries the Orbbec SDK).
KIT_STREAMER = r'''
import ctypes as C, sys, time, collections, socket, struct, zlib, json, select
PORT = int(sys.argv[1])
ob = C.CDLL("libOrbbecSDK.so.2.9.3")
P = C.c_void_p; EP = C.POINTER(P)
class V3(C.Structure): _fields_ = [("x", C.c_float), ("y", C.c_float), ("z", C.c_float)]
class Ext(C.Structure): _fields_ = [("rot", C.c_float * 9), ("trans", C.c_float * 3)]
def fn(name, res, *args):
    f = getattr(ob, name); f.restype = res; f.argtypes = list(args); return f
errmsg = fn("ob_error_get_message", C.c_char_p, P)
def call(name, res, argt, *a):
    e = P(); r = fn(name, res, *argt, EP)(*a, C.byref(e))
    if e.value: raise RuntimeError(name + ": " + errmsg(e).decode(errors="replace"))
    return r
ctx = call("ob_create_context", P, [])
lst = call("ob_query_device_list", P, [P], ctx)
if not call("ob_device_list_get_count", C.c_uint32, [P], lst):
    print("E no camera found", flush=True); sys.exit(1)
dev = call("ob_device_list_get_device", P, [P, C.c_uint32], lst, 0)
pipe = call("ob_create_pipeline_with_device", P, [P], dev)

# IMU: accelerometer (sensor 4) and gyroscope (sensor 5) at 200 Hz
imu = collections.deque(maxlen=4000)
CB = C.CFUNCTYPE(None, P, P)
ts_us = fn("ob_frame_get_timestamp_us", C.c_uint64, P, EP)
delf = fn("ob_delete_frame", None, P, EP)
val = {4: fn("ob_accel_frame_get_value", V3, P, EP), 5: fn("ob_gyro_frame_get_value", V3, P, EP)}
def mk(kind):
    def cb(frame, _):
        e = P(); v = val[kind](frame, C.byref(e)); t = ts_us(frame, C.byref(e))
        imu.append(struct.pack("<BQfff", kind, t, v.x, v.y, v.z)); delf(frame, C.byref(e))
    return CB(cb)
keep = []; accel_profile = None
for kind, rate_fn in ((4, "ob_accel_stream_profile_get_sample_rate"), (5, "ob_gyro_stream_profile_get_sample_rate")):
    s = call("ob_device_get_sensor", P, [P, C.c_int], dev, kind)
    pl = call("ob_sensor_get_stream_profile_list", P, [P], s)
    profs = [call("ob_stream_profile_list_get_profile", P, [P, C.c_int], pl, i) for i in range(call("ob_stream_profile_list_get_count", C.c_uint32, [P], pl))]
    rates = [call(rate_fn, C.c_int, [P], p) for p in profs]
    pick = profs[rates.index(8) if 8 in rates else 0]          # 8 = 200 Hz
    if kind == 4: accel_profile = pick
    cb = mk(kind); keep.append((s, cb))
    call("ob_sensor_start", None, [P, P, CB, P], s, pick, cb, None)

# how the IMU sits relative to the depth camera
hello = {}
pl = call("ob_pipeline_get_stream_profile_list", P, [P, C.c_int], pipe, 3)
for i in range(call("ob_stream_profile_list_get_count", C.c_uint32, [P], pl)):
    p = call("ob_stream_profile_list_get_profile", P, [P, C.c_int], pl, i)
    if (call("ob_video_stream_profile_get_width", C.c_uint32, [P], p), call("ob_video_stream_profile_get_height", C.c_uint32, [P], p)) == (640, 576):
        e = call("ob_stream_profile_get_extrinsic_to", Ext, [P, P], accel_profile, p)
        hello["imu_to_depth"] = list(e.rot); break

# video: depth 640x576 raw 16-bit (format 8), colour 3840x2160 MJPEG (format 5), both 30 fps.
# Every depth frame is forwarded; a full-resolution colour still goes with every 3rd one (10 a second).
cfg = call("ob_create_config", P, [])
ev = fn("ob_config_enable_video_stream", None, P, C.c_int, C.c_uint32, C.c_uint32, C.c_uint32, C.c_int, EP)
for args in ((3, 640, 576, 30, 8), (2, 3840, 2160, 30, 5)):
    e = P(); ev(cfg, *args, C.byref(e))
    if e.value: print("E " + errmsg(e).decode(), flush=True); sys.exit(1)
call("ob_pipeline_start_with_config", None, [P, P], pipe, cfg)

srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("0.0.0.0", PORT)); srv.listen(1); srv.setblocking(False)
print("I streaming on port %d" % PORT, flush=True)
conn = None; idle_since = time.time(); had_client = False; count = 0
set_bool = fn("ob_device_set_bool_property", None, P, C.c_int, C.c_bool, EP)
set_int = fn("ob_device_set_int_property", None, P, C.c_int, C.c_int32, EP)
def commands():                      # 9-byte requests from the Mac: b"B" or b"I", property id, value
    try:
        while select.select([conn], [], [], 0)[0]:
            cmd = conn.recv(9)
            if len(cmd) < 9: break
            k, pid, v = struct.unpack("<cii", cmd); e = P()
            set_bool(dev, pid, bool(v), C.byref(e)) if k == b"B" else set_int(dev, pid, v, C.byref(e))
            if e.value: print("W property %d: %s" % (pid, errmsg(e).decode(errors="replace")), flush=True)
    except OSError: pass
def send(kind, payload):
    global conn, idle_since
    try: conn.sendall(kind + struct.pack("<I", len(payload)) + payload)
    except OSError:
        conn = None; idle_since = time.time()
while True:
    if conn is None:
        imu.clear()
        try:
            conn, _ = srv.accept(); conn.settimeout(3); conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            had_client = True; send(b"H", json.dumps(hello).encode())
        except OSError:
            if time.time() - idle_since > (45 if had_client else 120): break      # nobody watching: give the camera back
    fs = call("ob_pipeline_wait_for_frameset", P, [P, C.c_uint32], pipe, 100)
    if fs:
        c = call("ob_frameset_get_frame", P, [P, C.c_int], fs, 2); d = call("ob_frameset_get_frame", P, [P, C.c_int], fs, 3)
        if conn is not None and c and d:
            count += 1
            jpg = C.string_at(call("ob_frame_get_data", P, [P], c), call("ob_frame_get_data_size", C.c_uint32, [P], c)) if count % 3 == 1 else b""
            dep = C.string_at(call("ob_frame_get_data", P, [P], d), call("ob_frame_get_data_size", C.c_uint32, [P], d))
            send(b"F", struct.pack("<QI", call("ob_frame_get_timestamp_us", C.c_uint64, [P], d), len(jpg)) + jpg + zlib.compress(dep, 1))
        for f in (c, d, fs):
            if f: call("ob_delete_frame", None, [P], f)
    if conn is not None: commands()
    if conn is not None and imu:
        out = []
        while imu: out.append(imu.popleft())
        send(b"M", b"".join(out))
print("I streamer exiting", flush=True)
'''


def qmul(a, b):
    return (a[0]*b[0]-a[1]*b[1]-a[2]*b[2]-a[3]*b[3], a[0]*b[1]+a[1]*b[0]+a[2]*b[3]-a[3]*b[2],
            a[0]*b[2]-a[1]*b[3]+a[2]*b[0]+a[3]*b[1], a[0]*b[3]+a[1]*b[2]-a[2]*b[1]+a[3]*b[0])


def qrot(q):
    w, x, y, z = q
    return np.array([[1-2*(y*y+z*z), 2*(x*y-w*z), 2*(x*z+w*y)],
                     [2*(x*y+w*z), 1-2*(x*x+z*z), 2*(y*z-w*x)],
                     [2*(x*z-w*y), 2*(y*z+w*x), 1-2*(x*x+y*y)]])


class Fusion:
    """Orientation from the IMU (Mahony filter): gyroscope for fast motion, gravity to keep tilt honest.
    q rotates IMU coordinates into a world frame with z up. At rest the accelerometer vector points UP
    (it measures the support force, not gravity itself), confirmed on this kit by which way up the
    levelled picture comes out."""

    def __init__(self):
        self.q = None
        self.accel = (0.0, 0.0, 0.0)
        self.gyro = (0.0, 0.0, 0.0)
        self.last_t = None
        self.count = 0
        self.rate = 0.0
        self._t0, self._n0 = time.time(), 0
        self.updated = 0.0
        self.bias = [0.0, 0.0, 0.0]        # gyro offset, measured whenever the unit sits still
        self.scale = 1.0                   # 1 = gyro reports rad/s, pi/180 = deg/s (detected from motion)
        self.unit = "rad/s (assumed)"
        self._recent = []
        self._win = None
        self._ratios = []
        self.imu_to_depth = None           # 3x3, from the camera's own calibration
        self.down_cam = None               # smoothed gravity direction in depth-camera coordinates

    def up_body(self):                     # world "up" in IMU coordinates, from q
        w, x, y, z = self.q
        return (2*(x*z - w*y), 2*(y*z + w*x), w*w - x*x - y*y + z*z)

    def on_accel(self, a):
        self.accel = a
        n = math.sqrt(sum(c*c for c in a))
        if n < 5:
            return
        if self.imu_to_depth is not None:
            d = -(self.imu_to_depth @ (np.array(a) / n))
            self.down_cam = d if self.down_cam is None else self.down_cam * 0.95 + d * 0.05
        if self.q is None:                 # start level: shortest rotation taking measured up to world +z
            u = [c / n for c in a]
            w = 1 + u[2]
            q = (0.0, 1.0, 0.0, 0.0) if w < 1e-6 else (w, u[1], -u[0], 0.0)
            m = math.sqrt(sum(c*c for c in q))
            self.q = tuple(c / m for c in q)

    def on_gyro(self, t, g):
        self.gyro = g
        self.count += 1
        now = time.time()
        if now - self._t0 >= 1:
            self.rate = (self.count - self._n0) / (now - self._t0)
            self._t0, self._n0 = now, self.count
        step = 0 if self.last_t is None else t - self.last_t
        self.last_t = t
        dt = step / 1e3 if step < 200 else step / 1e6     # IMU frames carry millisecond timestamps
        if self.q is None or not 0 < dt < 0.2:
            return
        a = self.accel
        n = math.sqrt(sum(c*c for c in a))
        self._recent.append(g)
        if len(self._recent) >= 200:       # a quiet second means the unit is at rest and the mean is pure bias
            mean = [sum(r[i] for r in self._recent) / len(self._recent) for i in range(3)]
            spread = max(max(abs(r[i] - mean[i]) for r in self._recent) for i in range(3))
            if spread < 0.006 / self.scale:
                self.bias = mean
            self._recent = []
        raw = [g[i] - self.bias[i] for i in range(3)]
        self._detect_unit(raw, a, n, dt)
        wx, wy, wz = (c * self.scale for c in raw)
        if abs(n - 9.81) < 1.5:            # trust the accelerometer only when it measures roughly gravity alone
            v = self.up_body()
            ax, ay, az = (c / n for c in a)
            kp = 2.0
            wx += kp * (ay*v[2] - az*v[1])
            wy += kp * (az*v[0] - ax*v[2])
            wz += kp * (ax*v[1] - ay*v[0])
        ang = math.sqrt(wx*wx + wy*wy + wz*wz) * dt
        if ang > 1e-9:
            s = math.sin(ang / 2) / (ang / dt)
            q = qmul(self.q, (math.cos(ang / 2), wx*s, wy*s, wz*s))
            m = math.sqrt(sum(c*c for c in q))
            self.q = tuple(c / m for c in q)
        self.updated = now

    def _detect_unit(self, raw, a, n, dt):
        """Compare how far gravity swung (accelerometer) with the gyro's own total over half a second."""
        if self.unit.endswith("(measured)") or abs(n - 9.81) > 2.5:
            self._win = None
            return
        u = [c / n for c in a]
        perp = [raw[i] - sum(raw[j] * u[j] for j in range(3)) * u[i] for i in range(3)]
        if self._win is None:
            self._win = [0.0, u, [0.0, 0.0, 0.0]]
        w = self._win
        w[0] += dt
        for i in range(3):
            w[2][i] += perp[i] * dt
        if w[0] >= 0.5:
            swing = math.acos(max(-1, min(1, sum(u[i] * w[1][i] for i in range(3)))))
            gyro = math.sqrt(sum(c * c for c in w[2]))
            if swing > 0.2 and gyro > 1e-6:
                self._ratios.append(swing / gyro)
                if len(self._ratios) >= 4:
                    r = sorted(self._ratios)[len(self._ratios) // 2]
                    self.scale = math.pi / 180 if r < 0.15 else 1.0
                    self.unit = ("deg/s" if r < 0.15 else "rad/s") + " (measured)"
            self._win = None

    def live(self):
        return self.q is not None and time.time() - self.updated < 1.0

    def state(self):
        d = {"live": self.live(), "rate_hz": round(self.rate), "accel": [round(c, 2) for c in self.accel],
             "gyro_dps": [round(math.degrees((self.gyro[i] - self.bias[i]) * self.scale), 1) for i in range(3)],
             "gyro_unit": self.unit}
        if self.q:
            d["q"] = [round(c, 5) for c in self.q]
            d["tilt_deg"] = round(math.degrees(math.acos(min(1, abs(self.up_body()[2])))), 1)   # IMU z axis vs vertical
        return d


def level_matrix(down):
    """Rotation from depth-camera coordinates to a levelled frame: y along gravity, z the camera's heading."""
    y = down / np.linalg.norm(down)
    z = np.array([0.0, 0.0, 1.0]) - y[2] * y
    if np.linalg.norm(z) < 0.2:            # looking straight up or down: fall back to the camera's x axis
        z = np.cross(np.array([1.0, 0.0, 0.0]), y)
    z /= np.linalg.norm(z)
    return np.stack([np.cross(y, z), y, z])


class Recorder:
    """Saves every frame exactly as it arrives (colour JPEG, depth, IMU) under ./recordings/rec_<time>/
    so the room can be reconstructed offline (see cloud_splat.py). Layout:
      color/000000.jpg ...   the camera's own full-resolution JPEG stills (about 10 a second), named by frame index
      depth.bin              zlib blocks, one per frame (30 a second): uint16 depth image in millimetres, 0 = no reading
      frames.csv             index, capture time (us), offset and length of the depth block, 1 if the frame has a still
      imu.bin                records "<BQfff": sensor (4 accel, 5 gyro), time, x, y, z
      calib.json             camera calibration"""

    def __init__(self):
        self.lock = threading.Lock()
        self.dir = None
        self.n = self.bytes = 0
        self.t0 = self.secs = 0.0
        self.name = None

    def start(self, color_wh=(W, H), depth_wh=(DW, DH)):
        with self.lock:
            if self.dir:
                return
            name = time.strftime("rec_%Y%m%d_%H%M%S")
            d = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "recordings", name)
            os.makedirs(os.path.join(d, "color"))
            with open(os.path.join(d, "calib.json"), "w") as f:
                kc, kd = K_COLOR.copy(), K_DEPTH.copy()      # the camera's intrinsics scale exactly with resolution
                kc[:2] *= color_wh[0] / W
                kd[:2] *= depth_wh[0] / DW
                json.dump({"color": {"w": color_wh[0], "h": color_wh[1], "K": kc.tolist(), "dist_opencv_k1k2p1p2k3k4k5k6": D_COLOR.tolist()},
                           "depth": {"w": depth_wh[0], "h": depth_wh[1], "K": kd.tolist(), "dist_opencv_k1k2p1p2k3k4k5k6": D_DEPTH.tolist()},
                           "depth_to_color": {"R": R_D2C.tolist(), "T_mm": T_D2C.tolist()}}, f, indent=1)
            self.depth = open(os.path.join(d, "depth.bin"), "wb")
            self.imu = open(os.path.join(d, "imu.bin"), "wb")
            self.idx = open(os.path.join(d, "frames.csv"), "w")
            self.idx.write("index,time_us,depth_offset,depth_bytes,has_color\n")
            self.stills = 0
            self.n = self.bytes = self.off = 0
            self.t0, self.name, self.dir = time.time(), name, d

    def frame(self, ts, jpg, depth_z):
        with self.lock:
            if not self.dir:
                return
            if jpg:
                with open(os.path.join(self.dir, "color", "%06d.jpg" % self.n), "wb") as f:
                    f.write(jpg)
                self.stills += 1
            self.depth.write(depth_z)
            self.idx.write("%d,%d,%d,%d,%d\n" % (self.n, ts, self.off, len(depth_z), 1 if jpg else 0))
            self.off += len(depth_z)
            self.bytes += len(jpg or b"") + len(depth_z)
            self.n += 1

    def motion(self, body):
        with self.lock:
            if self.dir:
                self.imu.write(body)

    def stop(self):
        with self.lock:
            if not self.dir:
                return
            for f in (self.depth, self.imu, self.idx):
                f.close()
            self.secs, self.dir = time.time() - self.t0, None

    def state(self):
        on = self.dir is not None
        return {"on": on, "frames": self.n, "stills": getattr(self, "stills", 0), "seconds": round(time.time() - self.t0 if on else self.secs),
                "mb": round(self.bytes / 1e6), "name": self.name}


class DirectStream:
    """Starts the streamer on the kit, then reads colour + depth + IMU from it over TCP."""

    def __init__(self, host, fusion):
        self.host, self.fusion = host, fusion
        self.rec = Recorder()
        self.sock = None
        self.color_wh, self.depth_wh = (W, H), (DW, DH)   # what the kit actually sends
        self.depth_full = None        # newest depth image at the kit's full resolution
        self.sharp = self.luma = 0.0  # sharpness and brightness of the newest colour still
        self.stills = 0
        self.latest = None            # (index, bgr, timestamp_us, depth in millimetres as uint16 image)
        self.frames = 0
        self.fps = 0.0
        self.error = "starting the streamer on the kit"
        self.closing = False
        fd, self.askpass = tempfile.mkstemp(prefix="askpass-", suffix=".sh")
        os.write(fd, ("#!/bin/sh\necho %s\n" % KIT_PASSWORD).encode())
        os.close(fd)
        os.chmod(self.askpass, 0o700)
        threading.Thread(target=self._run, daemon=True).start()

    def _ssh(self, command, data=None):
        env = dict(os.environ, SSH_ASKPASS=self.askpass, SSH_ASKPASS_REQUIRE="force")
        return subprocess.run(
            ["ssh", "-o", "StrictHostKeyChecking=accept-new", "-o", "PreferredAuthentications=password",
             "-o", "PubkeyAuthentication=no", "-o", "ConnectTimeout=8", f"{KIT_USER}@{self.host}", command],
            env=env, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)

    def _launch(self):
        if self._ssh("cat > /tmp/dv_stream.py", KIT_STREAMER.encode()).returncode:
            raise IOError("cannot reach the kit over SSH")
        # Detached on the kit, so Flowbit is restored even if this Mac disappears. The Orbbec SDK looks for
        # its depth plugin under ./extensions/, which Determ ships one level up, hence the symlink.
        inner = ("mkdir -p extensions && ln -sfn ../depthengine extensions/depthengine; "
                 f"exec python3 -u /tmp/dv_stream.py {KIT_PORT}")
        run = (f"docker run --rm --name {KIT_NAME} --runtime nvidia --privileged --network host -v /tmp:/tmp "
               f"-v /usr/local/cuda:/usr/local/cuda -u root --entrypoint sh -w {KIT_DIR} "
               f"-e LD_LIBRARY_PATH={KIT_DIR}:/usr/local/cuda/lib64 -e NVIDIA_VISIBLE_DEVICES=all "
               f"-e NVIDIA_DRIVER_CAPABILITIES=all {KIT_IMAGE} -c '{inner}'")
        self._ssh(f"docker kill {KIT_NAME} >/dev/null 2>&1; docker stop -t 5 {KIT_FLOWBIT} >/dev/null; "
                  f"nohup sh -c \"{run}; docker start {KIT_FLOWBIT}\" >/tmp/dv_stream.log 2>&1 &")

    def close(self):
        if self.closing:
            return
        self.closing = True
        print("Giving the camera back to the Flowbit client…", flush=True)
        try:
            self._ssh(f"docker kill {KIT_NAME} >/dev/null 2>&1; sleep 2; docker start {KIT_FLOWBIT} >/dev/null")
        finally:
            os.unlink(self.askpass)

    def _run(self):
        while not self.closing:
            try:
                sock = None
                try:
                    sock = socket.create_connection((self.host, KIT_PORT), timeout=3)   # already running?
                except OSError:
                    self.error = "starting the streamer on the kit"
                    self._launch()
                    for _ in range(40):
                        time.sleep(1)
                        try:
                            sock = socket.create_connection((self.host, KIT_PORT), timeout=3)
                            break
                        except OSError:
                            pass
                if sock is None:
                    log = self._ssh("tail -3 /tmp/dv_stream.log").stdout.decode(errors="replace").strip()
                    raise IOError("streamer did not start: " + log[-200:])
                self._read(sock)
            except Exception as e:
                self.error = str(e) or repr(e)
            time.sleep(2)

    def set_prop(self, pid, value, boolean=False):
        """Change a camera setting on the kit (Orbbec property id)."""
        try:
            self.sock.sendall(struct.pack("<cii", b"B" if boolean else b"I", pid, int(value)))
        except (OSError, AttributeError):
            pass

    def _read(self, sock):
        self.sock = sock
        bgr = None
        sock.settimeout(5)
        f = sock.makefile("rb")
        n, t0, n0 = 0, time.time(), 0

        def exact(k):
            b = f.read(k)
            if len(b) < k:
                raise IOError("stream from the kit ended")
            return b

        while not self.closing:
            kind = exact(1)
            body = exact(struct.unpack("<I", exact(4))[0])
            if kind == b"F":
                ts, jl = struct.unpack_from("<QI", body)
                self.rec.frame(ts, body[12:12 + jl] if jl else None, body[12 + jl:])
                full = np.frombuffer(zlib.decompress(body[12 + jl:]), "<u2")
                k = int(round(math.sqrt(full.size / (DW * DH))))
                if k < 1 or full.size != DW * DH * k * k:
                    continue
                full = full.reshape(DH * k, DW * k)
                depth = full[::k, ::k]                    # tracking and the live voxels work at 320x288
                if jl:                                    # a colour still came with this frame
                    data = np.frombuffer(body, np.uint8, jl, 12)
                    big = cv2.imdecode(data, cv2.IMREAD_REDUCED_COLOR_2 if self.color_wh[0] >= 2 * W else cv2.IMREAD_COLOR)
                    if big is None:
                        continue
                    if self.stills == 0:
                        self.color_wh = cv2.imdecode(data, cv2.IMREAD_COLOR).shape[1::-1]
                    bgr = big if big.shape[:2] == (H, W) else cv2.resize(big, (W, H), interpolation=cv2.INTER_AREA)
                    grey = cv2.cvtColor(bgr[::2, ::2], cv2.COLOR_BGR2GRAY)
                    self.sharp, self.luma = float(cv2.Laplacian(grey, cv2.CV_64F).var()), float(grey.mean())
                    self.stills += 1
                if bgr is None:
                    continue
                self.depth_full, self.depth_wh = full, (DW * k, DH * k)
                self.latest = (n, bgr, ts, depth)
                n += 1
                self.frames, self.error = n, None
                if time.time() - t0 >= 2:
                    self.fps = (n - n0) / (time.time() - t0)
                    t0, n0 = time.time(), n
            elif kind == b"M":
                self.rec.motion(body)
                for k, t, x, y, z in struct.iter_unpack("<BQfff", body):
                    if k == 4:
                        self.fusion.on_accel((x, y, z))
                    else:
                        self.fusion.on_gyro(t, (x, y, z))
            elif kind == b"H":
                rot = json.loads(body).get("imu_to_depth")
                if rot:
                    self.fusion.imu_to_depth = np.array(rot).reshape(3, 3)


class Viewer:
    def __init__(self, stream, voxel, fusion=None):
        self.s = stream
        self.fusion = fusion            # IMU orientation (direct source only)
        self.L = np.eye(3)              # display rotation for the live view: gravity-levelled when the IMU is live
        self.L0 = None                  # the same, frozen for the lifetime of a scan
        self._q_prev = None
        self.view = {"rot": 0, "zmax": 5.0, "voxel": voxel}
        self.jpeg = {}
        self.voxbin = pack(np.zeros((0, 3)), np.zeros((0, 3)), voxel)
        self.stats = {}
        self.scanning = False
        self.exposure_ms = None         # None = the camera's auto exposure; otherwise fixed, with gain steered here
        self.gain, self._gain_at = 40.0, 0
        self.tracker = Tracker()
        self.map = None
        self.cmds = []
        self.last_save = None
        self._mapcache = (None, b"")
        threading.Thread(target=self._loop, daemon=True).start()

    # ---- commands from the page -------------------------------------------------------------
    def command(self, cmd):
        if cmd == "save":
            return self.save()
        rec = getattr(self.s, "rec", None)
        if cmd in ("rec_start", "rec_stop"):
            if rec is None:
                return {"ok": False, "error": "recording needs --source direct"}
            rec.start(self.s.color_wh, self.s.depth_wh) if cmd == "rec_start" else rec.stop()
            return dict(rec.state(), ok=True)
        if cmd.startswith("exp_"):
            if rec is None:
                return {"ok": False, "error": "exposure control needs --source direct"}
            self.exposure_ms = None if cmd == "exp_auto" else float(cmd[4:])
            if self.exposure_ms is None:
                self.s.set_prop(2000, 1, True)                              # OB_PROP_COLOR_AUTO_EXPOSURE_BOOL
            else:
                self.s.set_prop(2000, 0, True)
                self.s.set_prop(2001, round(self.exposure_ms * 10))         # OB_PROP_COLOR_EXPOSURE_INT, units of 0.1 ms
                self.s.set_prop(2002, int(self.gain))                       # OB_PROP_COLOR_GAIN_INT, 0..80
            return {"ok": True}
        self.cmds.append(cmd)
        return {"ok": True}

    def _apply_commands(self):
        while self.cmds:
            cmd = self.cmds.pop(0)
            if cmd == "start":
                if self.map is None:
                    self.tracker.reset()
                    self.map = VoxelMap(float(np.clip(self.view["voxel"], 0.01, 0.1)))
                    self.L0 = self.L.copy()
                self.scanning = True
            elif cmd == "pause":
                self.scanning = False
            elif cmd == "reset":
                self.scanning = False
                self.map = None
                self.tracker.reset()

    def save(self):
        if self.map is None:
            return {"ok": False, "error": "nothing scanned yet"}
        centres, rgb, _ = self.map.solid()
        if not len(centres):
            return {"ok": False, "error": "nothing scanned yet"}
        import os
        folder = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scans")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, time.strftime("room_%Y%m%d_%H%M%S.ply"))
        rec = np.zeros(len(centres), dtype=[("x", "<f4"), ("y", "<f4"), ("z", "<f4"), ("r", "u1"), ("g", "u1"), ("b", "u1")])
        rec["x"], rec["y"], rec["z"] = centres[:, 0], -centres[:, 1], -centres[:, 2]     # y up, as most viewers expect
        rgb = np.clip(rgb, 0, 255)
        rec["r"], rec["g"], rec["b"] = rgb[:, 0], rgb[:, 1], rgb[:, 2]
        with open(path, "wb") as fh:
            fh.write(("ply\nformat binary_little_endian 1.0\ncomment Determ Voxel scan, metres, voxel %.3f m\n"
                      "element vertex %d\nproperty float x\nproperty float y\nproperty float z\n"
                      "property uchar red\nproperty uchar green\nproperty uchar blue\nend_header\n"
                      % (self.map.size, len(rec))).encode())
            fh.write(rec.tobytes())
        self.last_save = path
        return {"ok": True, "path": path, "points": int(len(rec))}

    def map_payload(self, have_version):
        if self.map is None:
            return pack(np.zeros((0, 3)), np.zeros((0, 3)), 0.02, 0) if have_version != 0 else None
        rot = int(self.view["rot"]) % 4
        tag = (id(self.map), self.map.version, rot)
        if tag != self._mapcache[0]:
            centres, rgb, ver = self.map.solid()
            self._mapcache = (tag, pack(centres, rgb, self.map.size, ver * 4 + rot, rot_z(rot) @ self.L0))
        return None if have_version == self.map.version * 4 + rot else self._mapcache[1]

    # ---- per-frame work ---------------------------------------------------------------------
    def _publish(self, name, img):
        ok, enc = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 82])
        self.jpeg[name] = enc.tobytes()

    @staticmethod
    def _label(img, text, scale, colour=(255, 255, 255)):
        cv2.putText(img, text, (14, int(38 * scale)), cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), 4)
        cv2.putText(img, text, (14, int(38 * scale)), cv2.FONT_HERSHEY_SIMPLEX, scale, colour, 2)

    def _cloud(self, mm, valid, bgr):
        """Depth image -> points in the depth camera frame (metres) with RGB, minus edge noise."""
        z = mm.astype(np.float32)
        jump = np.zeros_like(z)
        jump[:, 1:] = np.maximum(jump[:, 1:], np.abs(z[:, 1:] - z[:, :-1]))
        jump[:, :-1] = np.maximum(jump[:, :-1], np.abs(z[:, 1:] - z[:, :-1]))
        jump[1:, :] = np.maximum(jump[1:, :], np.abs(z[1:, :] - z[:-1, :]))
        jump[:-1, :] = np.maximum(jump[:-1, :], np.abs(z[1:, :] - z[:-1, :]))
        keep = (valid & (z < self.view["zmax"] * 1000) & (jump < 0.04 * z + 10)).reshape(-1)
        zz = z.reshape(-1)[keep].astype(np.float64)
        self._feat_src = None
        if len(zz) < 10:
            return np.zeros((0, 3)), np.zeros((0, 3))
        P = np.stack([RAYS[keep, 0] * zz, RAYS[keep, 1] * zz, zz], 1)          # millimetres
        Pc = P @ R_D2C.T + T_D2C
        uv, _ = cv2.projectPoints(Pc, np.zeros(3), np.zeros(3), K_COLOR, D_COLOR)
        uv = np.round(uv.reshape(-1, 2)).astype(int)
        inside = (uv[:, 0] >= 0) & (uv[:, 0] < W) & (uv[:, 1] >= 0) & (uv[:, 1] < H) & (Pc[:, 2] > 0)
        rgb = np.full((len(P), 3), 90.0)
        rgb[inside] = bgr[uv[inside, 1], uv[inside, 0], ::-1]
        self._feat_src = (bgr, uv, P / 1000.0)
        return P / 1000.0, rgb

    def _loop(self):
        last = -1
        n = 0
        while True:
            cur = self.s.latest
            if cur is None or cur[0] == last:
                time.sleep(0.004)
                continue
            last, bgr, ts, payload = cur
            t0 = time.time()
            if isinstance(payload, np.ndarray):          # direct source: raw millimetres, 0 = no reading
                mm = payload.astype(np.int64)
                valid = mm > 0
            else:                                         # Flowbit source: RVL bytes, offset by 4095
                try:
                    depth = rvl_decode(payload)
                except Exception:
                    continue
                valid = depth > INVALID
                mm = np.where(valid, depth + 4095, 0)
            n += 1
            rot = int(self.view["rot"]) % 4
            imu = self.fusion is not None and self.fusion.live() and self.fusion.down_cam is not None
            hint = None
            if imu:
                down, q_now = self.fusion.down_cam, self.fusion.q
                self.L = level_matrix(down)               # keep the 3D view level whatever way the kit is held
                img_rot = (int(round(math.atan2(-down[0], down[1]) / (math.pi / 2))) + rot) % 4
                if self._q_prev is not None:              # how the camera turned since the last frame, from the gyro
                    E = self.fusion.imu_to_depth
                    hint = E @ (qrot(self._q_prev).T @ qrot(q_now)) @ E.T
                self._q_prev = q_now
            else:
                self.L, img_rot, self._q_prev = np.eye(3), rot, None
            self._apply_commands()
            stills = getattr(self.s, "stills", 0)
            if self.exposure_ms is not None and stills - self._gain_at >= 5:     # fixed exposure: hold brightness with gain
                self._gain_at = stills
                new = float(np.clip(self.gain + np.clip((105 - self.s.luma) / 5, -6, 6), 0, 80))
                if round(new) != round(self.gain):
                    self.s.set_prop(2002, round(new))
                self.gain = new
            disp = rot_z(rot) @ (self.L0 if (self.map is not None and self.L0 is not None) else self.L)

            centre = mm[DH // 2 - 4: DH // 2 + 4, DW // 2 - 4: DW // 2 + 4]
            centre = centre[centre > 0]
            cd = float(np.median(centre)) / 1000 if centre.size else None

            P, rgb = self._cloud(mm, valid, bgr)
            size = float(np.clip(self.view["voxel"], 0.005, 0.2))
            tracked = True
            if self.scanning:
                size = self.map.size
                pin = cv2.remap((mm / 1000.0).astype(np.float32), UND1, UND2, cv2.INTER_NEAREST)
                src = self._feat_src
                tracked = self.tracker.track(pin, lambda: features(*src) if src else None, hint)
                T = self.tracker.T
                P = P @ T[:3, :3].T + T[:3, 3]
                if tracked and len(P) and (self.tracker.new_kf or n % 3 == 0):
                    self.map.add(*voxelise(P, rgb, size))
            elif self.map is not None:              # paused: keep showing the live frame where the camera last was
                T = self.tracker.T
                P = P @ T[:3, :3].T + T[:3, 3]

            # live frame as voxels (+ a small axis marker at the camera while a scan exists)
            if len(P):
                keys, csum, cnt = voxelise(P, rgb, size)
                centres, vcol = key_centres(keys, size), csum / cnt[:, None]
                if not tracked:
                    vcol = vcol * 0.35 + np.array([170.0, 20.0, 20.0])
            else:
                centres, vcol = np.zeros((0, 3)), np.zeros((0, 3))
            if self.map is not None:
                T = self.tracker.T
                steps = np.arange(1, 9)[:, None] * size
                marker = np.concatenate([T[:3, 3] + steps * T[:3, a] * (2 if a == 2 else 1) for a in range(3)])
                mcol = np.repeat(np.array([[255, 60, 60], [60, 255, 60], [80, 140, 255]], float), 8, 0)
                centres, vcol = np.concatenate([centres, marker]), np.concatenate([vcol, mcol])
            self.voxbin = pack(centres, vcol, size, 0, disp)

            img = np.rot90(bgr, img_rot).copy()
            cw, ch = getattr(self.s, "color_wh", (W, H))
            self._label(img, f"RGB {cw}x{ch}  sharpness {getattr(self.s, 'sharp', 0):.0f}", 0.9)
            if self.scanning:
                self._label(img[int(H * 0 + 40):], "SCANNING" if tracked else "TRACKING LOST - go back to the last view",
                            0.9, (80, 255, 80) if tracked else (60, 60, 255))
            self._publish("rgb", img)

            zmax = self.view["zmax"] * 1000
            full = getattr(self.s, "depth_full", None)          # show the depth at the kit's full resolution
            dm = full.astype(np.float32) if full is not None else mm
            norm = np.clip((dm - 400) / (zmax - 400), 0, 1)
            col = cv2.applyColorMap((255 - norm * 255).astype(np.uint8), cv2.COLORMAP_TURBO)
            col[dm <= 0] = 0
            col = cv2.resize(col, (DW * 3, DH * 3), interpolation=cv2.INTER_NEAREST)
            cv2.drawMarker(col, (DW * 3 // 2, DH * 3 // 2), (255, 255, 255), cv2.MARKER_CROSS, 18, 1)
            col = np.rot90(col, img_rot).copy()
            self._label(col, f"Depth {dm.shape[1]}x{dm.shape[0]}  centre " + (f"{cd:.2f} m" if cd else "n/a"), 0.75)
            self._publish("depth", col)

            good = mm[valid]
            self.stats = {
                "fps": round(self.s.fps, 1), "frame": last, "capture_time_us": ts,
                "valid_depth_pct": round(100 * float(valid.mean()), 1), "centre_m": cd,
                "depth_near_m": round(float(np.percentile(good, 1)) / 1000, 2) if good.size else None,
                "depth_far_m": round(float(np.percentile(good, 99)) / 1000, 2) if good.size else None,
                "voxels": int(len(centres)), "voxel_size_m": size, "depth_bytes": len(payload), "imu": bool(imu),
                "process_ms": round(1000 * (time.time() - t0)),
                "rec": self.s.rec.state() if hasattr(self.s, "rec") else None,
                "sharp": round(getattr(self.s, "sharp", 0.0)), "luma": round(getattr(self.s, "luma", 0.0)),
                "exposure_ms": self.exposure_ms, "gain": round(self.gain),
                "color_wh": list(getattr(self.s, "color_wh", (W, H))), "depth_wh": list(getattr(self.s, "depth_wh", (DW, DH))),
                "scan": None if self.map is None else {
                    "on": self.scanning, "lost": bool(self.tracker.lost), "path_m": round(self.tracker.path, 2),
                    "keyframes": self.tracker.keyframes,
                    "fit": {k: (v if isinstance(v, str) else round(float(v), 4)) for k, v in self.tracker.quality.items()}, "map_voxels": int((self.map.seen >= 3).sum()),
                    "position_m": [round(float(x), 2) for x in self.tracker.T[:3, 3]],
                },
            }


PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><title>Determ Voxel viewer</title>
<style>
 body{margin:0;background:#101114;color:#e8e8ea;font:14px/1.4 -apple-system,system-ui,sans-serif}
 header{padding:10px 16px;display:flex;gap:14px;align-items:center;flex-wrap:wrap;border-bottom:1px solid #2a2c33}
 h1{font-size:16px;margin:0 8px 0 0} #stats,#scanstat{color:#a8abb5;font-variant-numeric:tabular-nums}
 #scanstat.bad,#recstat.bad{color:#ff6b6b;font-weight:600} #scanstat.good{color:#6fdc8c}
 main{display:grid;grid-template-columns:minmax(260px,1fr) 3fr;gap:12px;padding:12px}
 .side{display:flex;flex-direction:column;gap:12px}
 figure{margin:0;background:#17181d;border:1px solid #2a2c33;border-radius:8px;overflow:hidden}
 figcaption{padding:8px 12px;color:#a8abb5} img{display:block;width:100%;height:auto;max-height:38vh;object-fit:contain;background:#000}
 canvas{display:block;width:100%;height:82vh;cursor:grab;background:#0b0c0f;touch-action:none}
 button,label,select{font:inherit;color:inherit} select{background:#23252c;border:1px solid #3a3d47;border-radius:6px;padding:3px 6px} button{background:#23252c;border:1px solid #3a3d47;border-radius:6px;padding:4px 10px;cursor:pointer}
 button.go{background:#1f6f43;border-color:#2f9b60} button.stop{background:#7a5a12;border-color:#a87d1c}
 input[type=range]{vertical-align:middle;width:110px} .sep{width:1px;height:22px;background:#2a2c33}
 @media(max-width:900px){main{grid-template-columns:1fr}}
</style></head><body>
<header><h1>Determ Voxel dev kit</h1>
 <button id="scan" class="go">Start room scan</button>
 <button id="resetscan">Clear scan</button>
 <button id="save">Save .ply</button>
 <span id="scanstat"></span>
 <span class="sep"></span>
 <button id="rec" title="Saves every colour and depth frame to ./recordings/ for an offline, photo-quality reconstruction.">Record</button>
 <span id="recstat"></span>
 <label title="Shorter exposure = less motion blur but more grain. 10 ms is half the camera's usual indoor exposure.">exposure
  <select id="exp"><option value="auto">auto</option><option value="10">10 ms</option><option value="5">5 ms</option><option value="2.5">2.5 ms</option></select></label>
 <span class="sep"></span>
 <button id="rot" title="Extra quarter-turn for the camera pictures. With the IMU live they follow gravity automatically.">Rotate 90&deg;</button>
 <label>voxel <input type="range" id="vox" min="0.5" max="8" step="0.5" value="2"> <span id="vv">2</span> cm</label>
 <label>range <input type="range" id="zmax" min="1" max="7" step="0.5" value="4"> <span id="zv">4</span> m</label>
 <label><input type="checkbox" id="live" checked> live frame</label>
 <label><input type="checkbox" id="auto"> orbit</label>
 <button id="reset">Reset view</button>
 <span id="stats">connecting&hellip;</span></header>
<main>
 <div class="side">
  <figure><img id="rgb"><figcaption>RGB camera</figcaption></figure>
  <figure><img id="depth"><figcaption>Depth &mdash; red near, blue far, black = no reading</figcaption></figure>
  <figure id="imufig" style="display:none"><canvas id="imu" style="height:190px;cursor:default"></canvas>
   <figcaption>IMU &mdash; tilt <b id="itilt">–</b> &middot; accel <span id="iacc">–</span> m/s&sup2; &middot; gyro <span id="igyr">–</span> &deg;/s</figcaption></figure>
 </div>
 <figure><canvas id="gl"></canvas><figcaption id="cap">Voxels &mdash; drag to orbit, scroll to zoom, shift-drag to pan.</figcaption></figure>
</main>
<script>
const $=id=>document.getElementById(id);
let view={rot:0,zmax:4,voxel:0.02};
const send=()=>fetch('/view?'+new URLSearchParams(view));
$('rot').onclick=()=>{view.rot=(view.rot+1)%4;pivot=null;send()};
$('vox').oninput=e=>{view.voxel=e.target.value/100;$('vv').textContent=e.target.value;send()};
$('zmax').oninput=e=>{view.zmax=e.target.value;$('zv').textContent=e.target.value;send()};
send();
let scan=null;
const cmd=c=>fetch('/scan?cmd='+c).then(r=>r.json());
$('scan').onclick=()=>cmd(scan&&scan.on?'pause':'start');
$('exp').onchange=()=>cmd('exp_'+$('exp').value);
const SHARP_MIN=80; let rec=null; $('rec').onclick=()=>cmd(rec&&rec.on?'rec_stop':'rec_start');
$('resetscan').onclick=()=>{cmd('reset');pivot=null};
$('save').onclick=async()=>{const r=await cmd('save');$('cap').textContent=r.ok?`Saved ${r.points.toLocaleString()} voxels to ${r.path}`:('Not saved: '+r.error)};

for(const name of ['rgb','depth']){
  const img=$(name); let n=0;
  const next=()=>{img.src='/'+name+'.jpg?'+(n++)};
  img.onload=()=>requestAnimationFrame(next);
  img.onerror=()=>setTimeout(next,500);
  next();
}

const cv=$('gl'), gl=cv.getContext('webgl2',{antialias:true});
const VS=`#version 300 es
layout(location=0) in vec3 aPos; layout(location=1) in vec3 aNorm;
layout(location=2) in vec3 aOff; layout(location=3) in vec3 aCol;
uniform mat3 uRot; uniform mat4 uProj; uniform vec3 uPivot; uniform vec2 uPan; uniform float uSize,uDist;
out vec3 vCol;
void main(){
  vec3 flip=vec3(1.,-1.,-1.);
  vec3 p=uRot*((aOff+aPos*uSize-uPivot)*flip);
  p.xy+=uPan; p.z-=uDist;
  vec3 n=uRot*(aNorm*flip);
  float l=0.62+0.38*max(dot(n,normalize(vec3(0.35,0.55,0.75))),0.);
  vCol=aCol*l; gl_Position=uProj*vec4(p,1.);
}`;
const FS=`#version 300 es
precision mediump float; in vec3 vCol; out vec4 o; void main(){o=vec4(vCol,1.);}`;
function sh(t,s){const x=gl.createShader(t);gl.shaderSource(x,s);gl.compileShader(x);
  if(!gl.getShaderParameter(x,gl.COMPILE_STATUS))console.error(gl.getShaderInfoLog(x));return x}
const pr=gl.createProgram();gl.attachShader(pr,sh(gl.VERTEX_SHADER,VS));gl.attachShader(pr,sh(gl.FRAGMENT_SHADER,FS));
gl.linkProgram(pr);gl.useProgram(pr);
const U=n=>gl.getUniformLocation(pr,n);
const faces=[[0,0,1],[0,0,-1],[1,0,0],[-1,0,0],[0,1,0],[0,-1,0]], cube=[];
for(const n of faces){
  const a=[n[1],n[2],n[0]], b=[n[1]*a[2]-n[2]*a[1],n[2]*a[0]-n[0]*a[2],n[0]*a[1]-n[1]*a[0]];
  for(const [s,t] of [[-1,-1],[1,-1],[1,1],[-1,-1],[1,1],[-1,1]])
    cube.push((n[0]+s*a[0]+t*b[0])/2,(n[1]+s*a[1]+t*b[1])/2,(n[2]+s*a[2]+t*b[2])/2,n[0],n[1],n[2]);
}
const cb=gl.createBuffer();gl.bindBuffer(gl.ARRAY_BUFFER,cb);gl.bufferData(gl.ARRAY_BUFFER,new Float32Array(cube),gl.STATIC_DRAW);
function layer(){ // one set of instanced cubes
  const L={vao:gl.createVertexArray(),ob:gl.createBuffer(),kb:gl.createBuffer(),count:0,size:0.02,version:-1,pos:null};
  gl.bindVertexArray(L.vao);
  gl.bindBuffer(gl.ARRAY_BUFFER,cb);
  gl.enableVertexAttribArray(0);gl.vertexAttribPointer(0,3,gl.FLOAT,false,24,0);
  gl.enableVertexAttribArray(1);gl.vertexAttribPointer(1,3,gl.FLOAT,false,24,12);
  gl.bindBuffer(gl.ARRAY_BUFFER,L.ob);gl.enableVertexAttribArray(2);gl.vertexAttribPointer(2,3,gl.FLOAT,false,0,0);gl.vertexAttribDivisor(2,1);
  gl.bindBuffer(gl.ARRAY_BUFFER,L.kb);gl.enableVertexAttribArray(3);gl.vertexAttribPointer(3,3,gl.UNSIGNED_BYTE,true,0,0);gl.vertexAttribDivisor(3,1);
  return L;
}
function load(L,buf){
  const dv=new DataView(buf), n=dv.getUint32(0,true); L.size=dv.getFloat32(4,true); L.version=dv.getUint32(8,true);
  if(n>0){
    L.pos=new Float32Array(buf,12,n*3); const col=new Uint8Array(buf,12+n*12,n*3);
    gl.bindBuffer(gl.ARRAY_BUFFER,L.ob);gl.bufferData(gl.ARRAY_BUFFER,L.pos,gl.DYNAMIC_DRAW);
    gl.bindBuffer(gl.ARRAY_BUFFER,L.kb);gl.bufferData(gl.ARRAY_BUFFER,col,gl.DYNAMIC_DRAW);
  }
  L.count=n;
}
const liveL=layer(), mapL=layer();
gl.enable(gl.DEPTH_TEST);gl.enable(gl.CULL_FACE);

let pivot=null,yaw=0.35,pitch=0.2,dist=0,pan=[0,0],userDist=false;
function frame(L){ // centre the view on a layer once, then hold still
  const n=L.count,pos=L.pos; if(!n)return;
  let c=[0,0,0];for(let i=0;i<n*3;i++)c[i%3]+=pos[i];c=c.map(x=>x/n);
  let r=0;for(let i=0;i<n;i+=7)r=Math.max(r,Math.hypot(pos[3*i]-c[0],pos[3*i+1]-c[1],pos[3*i+2]-c[2]));
  pivot=c; if(!userDist)dist=Math.max(1.5,r*2.3);
}
async function pullLive(){
  try{load(liveL,await(await fetch('/voxels.bin')).arrayBuffer()); if(!pivot)frame(liveL)}catch(e){}
  setTimeout(pullLive,15);
}
async function pullMap(){
  try{const r=await fetch('/map.bin?v='+mapL.version); if(r.status===200)load(mapL,await r.arrayBuffer())}catch(e){}
  setTimeout(pullMap,300);
}
pullLive();pullMap();
$('reset').onclick=()=>{userDist=false;yaw=0.35;pitch=0.2;pan=[0,0];if(mapL.count>500)frame(mapL);else pivot=null};
let drag=null;
cv.onpointerdown=e=>{drag=[e.clientX,e.clientY];cv.setPointerCapture(e.pointerId);$('auto').checked=false};
cv.onpointerup=()=>drag=null;
cv.onpointermove=e=>{if(!drag)return;const dx=e.clientX-drag[0],dy=e.clientY-drag[1];drag=[e.clientX,e.clientY];
  if(e.shiftKey){pan[0]+=dx*dist/900;pan[1]-=dy*dist/900}
  else{yaw+=dx*0.006;pitch=Math.max(-1.55,Math.min(1.55,pitch+dy*0.006))}};
cv.addEventListener('wheel',e=>{e.preventDefault();dist=Math.max(0.15,dist*Math.exp(e.deltaY*0.0015));userDist=true},{passive:false});
let tPrev=performance.now();
function draw(t){
  const dt=(t-tPrev)/1000;tPrev=t; if($('auto').checked)yaw+=dt*0.4;
  const w=cv.clientWidth*devicePixelRatio|0,h=cv.clientHeight*devicePixelRatio|0;
  if(cv.width!==w||cv.height!==h){cv.width=w;cv.height=h}
  gl.viewport(0,0,w,h);gl.clearColor(0.043,0.047,0.059,1);gl.clear(gl.COLOR_BUFFER_BIT|gl.DEPTH_BUFFER_BIT);
  if(pivot){
    const cy=Math.cos(yaw),sy=Math.sin(yaw),cx=Math.cos(pitch),sx=Math.sin(pitch);
    gl.uniformMatrix3fv(U('uRot'),false,[cy,sx*sy,-cx*sy, 0,cx,sx, sy,-sx*cy,cx*cy]);
    const f=1/Math.tan(0.4),near=0.05,far=80,a=w/h;
    gl.uniformMatrix4fv(U('uProj'),false,[f/a,0,0,0, 0,f,0,0, 0,0,(far+near)/(near-far),-1, 0,0,2*far*near/(near-far),0]);
    gl.uniform3fv(U('uPivot'),pivot);gl.uniform2fv(U('uPan'),pan);gl.uniform1f(U('uDist'),dist);
    for(const L of [mapL,liveL]){
      if(!L.count||(L===liveL&&!$('live').checked))continue;
      gl.uniform1f(U('uSize'),L.size);gl.bindVertexArray(L.vao);gl.drawArraysInstanced(gl.TRIANGLES,0,36,L.count);
    }
  }
  requestAnimationFrame(draw);
}
requestAnimationFrame(draw);

// IMU model: the unit drawn as a box that follows the real one. Orange = the side facing up at rest, dark face = lens.
const ic=$('imu'), ix=ic.getContext('2d'); let iq=null, yawFix=null;
const n3=a=>{const l=Math.hypot(...a);return a.map(x=>x/l)}, d3=(a,b)=>a[0]*b[0]+a[1]*b[1]+a[2]*b[2], c3=(a,b)=>[a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]];
const qm=q=>{const [w,x,y,z]=q;return [[1-2*(y*y+z*z),2*(x*y-w*z),2*(x*z+w*y)],[2*(x*y+w*z),1-2*(x*x+z*z),2*(y*z-w*x)],[2*(x*z-w*y),2*(y*z+w*x),1-2*(x*x+y*y)]]};
const mv=(M,v)=>[d3(M[0],v),d3(M[1],v),d3(M[2],v)];
const HS=[0.055,0.075,0.035], EYE=n3([0.5,-0.8,0.5]), RIGHT=n3(c3([-EYE[0],-EYE[1],-EYE[2]],[0,0,1])), UPV=c3(RIGHT,[-EYE[0],-EYE[1],-EYE[2]]);
const FACES=[[[0,0,1],[242,140,40]],[[0,0,-1],[80,82,90]],[[-1,0,0],[38,40,48]],[[1,0,0],[150,153,160]],[[0,1,0],[125,128,136]],[[0,-1,0],[125,128,136]]];
function drawImu(){
  const w=ic.width=ic.clientWidth*devicePixelRatio|0, h=ic.height=ic.clientHeight*devicePixelRatio|0; ix.clearRect(0,0,w,h);
  if(iq){
    let R=qm(iq);
    if(yawFix===null){const f=mv(R,[-1,0,0]); yawFix=-1.9-Math.atan2(f[1],f[0])}   // start with the lens toward the viewer
    const c=Math.cos(yawFix), s=Math.sin(yawFix), Z=[[c,-s,0],[s,c,0],[0,0,1]];
    const S=h*4.2, px=p=>[w/2+d3(p,RIGHT)*S, h/2-d3(p,UPV)*S];
    const world=v=>mv(Z,mv(R,v));
    const quad=(n,scale,off,col)=>{const i=n.findIndex(x=>x!==0), j=(i+1)%3, k=(i+2)%3, pts=[];
      for(const [a,b] of [[-1,-1],[1,-1],[1,1],[-1,1]]){const p=[0,0,0];p[i]=n[i]*HS[i]*1.001;p[j]=(a*scale[0]+off[0])*HS[j];p[k]=(b*scale[1]+off[1])*HS[k];pts.push(px(world(p)))}
      const nw=world(n), l=0.55+0.45*Math.max(0,d3(nw,n3([0.2,-0.5,0.8])));
      ix.beginPath();pts.forEach((p,q)=>q?ix.lineTo(p[0],p[1]):ix.moveTo(p[0],p[1]));ix.closePath();
      ix.fillStyle='rgb('+col.map(v=>v*l|0).join(',')+')';ix.fill();ix.strokeStyle='#0b0c0f';ix.lineWidth=devicePixelRatio;ix.stroke()};
    for(const [n,col] of FACES){ if(d3(world(n),EYE)<=0)continue; quad(n,[1,1],[0,0],col);
      if(n[0]===-1){quad(n,[0.45,0.55],[0.35,0],[20,22,30]);quad(n,[0.18,0.3],[-0.55,0],[60,120,220])} }   // sensor window + lens
  }
  requestAnimationFrame(drawImu)}
drawImu();
async function pollImu(){let wait=1000;try{const s=await(await fetch('/imu')).json();
  $('imufig').style.display=s.live?'':'none';
  if(s.live){wait=33; iq=s.q; $('itilt').textContent=s.tilt_deg.toFixed(1)+'°';
    $('iacc').textContent=s.accel.map(v=>v.toFixed(1)).join(' '); $('igyr').textContent=s.gyro_dps.map(v=>v.toFixed(0)).join(' ')}
  }catch(e){} setTimeout(pollImu,wait)}
pollImu();
setInterval(async()=>{try{const s=await(await fetch('/stats')).json();
 if(s.fps===undefined){$('stats').textContent=s.error||'waiting for stream…';return}
 $('stats').textContent=`${s.fps} fps · depth ${s.depth_near_m}–${s.depth_far_m} m · ${s.voxels.toLocaleString()} live voxels @ ${(s.voxel_size_m*100).toFixed(1)} cm`;
 scan=s.scan; const b=$('scan'), st=$('scanstat');
 b.textContent=!scan?'Start room scan':(scan.on?'Pause scan':'Resume scan'); b.className=scan&&scan.on?'stop':'go';
 $('vox').disabled=!!scan;
 rec=s.rec; if(rec){$('rec').textContent=rec.on?'Stop recording':'Record';$('rec').className=rec.on?'stop':'';
  $('recstat').textContent=rec.on?('REC '+rec.seconds+' s, '+rec.stills+' stills, '+rec.mb+' MB'+(s.sharp<SHARP_MIN?' — BLURRED, slow down':'')):(rec.frames?('saved '+rec.stills+' stills in recordings/'+rec.name):'');$('recstat').className=rec.on?'bad':''}
 if(!scan){st.textContent='';st.className=''}
 else if(scan.on&&scan.lost){st.textContent='TRACKING LOST — point back at the last view';st.className='bad'}
 else{st.textContent=`${scan.on?'scanning':'paused'} · ${scan.map_voxels.toLocaleString()} voxels · moved ${scan.path_m} m · tracking by ${scan.fit.mode||'depth'}`;st.className=scan.on?'good':''}
 }catch(e){$('stats').textContent='viewer stopped'}},500);
</script></body></html>"""


def make_handler(viewer):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if u.path == "/":
                self._send(200, "text/html; charset=utf-8", PAGE.encode())
            elif u.path == "/stats":
                d = dict(viewer.stats)
                if viewer.s.error:
                    d["error"] = viewer.s.error
                self._send(200, "application/json", json.dumps(d).encode())
            elif u.path == "/view":
                for k, val in q.items():
                    if k in viewer.view:
                        try:
                            viewer.view[k] = float(val[0])
                        except ValueError:
                            pass
                self._send(200, "text/plain", b"ok")
            elif u.path == "/scan":
                cmd = q.get("cmd", [""])[0]
                if cmd in ("start", "pause", "reset", "save", "rec_start", "rec_stop", "exp_auto", "exp_10", "exp_5", "exp_2.5"):
                    self._send(200, "application/json", json.dumps(viewer.command(cmd)).encode())
                else:
                    self._send(400, "text/plain", b"unknown command")
            elif u.path == "/imu":
                f = viewer.fusion
                self._send(200, "application/json", json.dumps(f.state() if f else {"live": False}).encode())
            elif u.path == "/voxels.bin":
                self._send(200, "application/octet-stream", viewer.voxbin)
            elif u.path == "/map.bin":
                try:
                    have = int(q.get("v", ["-1"])[0])
                except ValueError:
                    have = -1
                data = viewer.map_payload(have)
                if data is None:
                    self._send(204, "application/octet-stream", b"")
                else:
                    self._send(200, "application/octet-stream", data)
            elif u.path in ("/rgb.jpg", "/depth.jpg"):
                data = viewer.jpeg.get(u.path[1:-4])
                self._send(200 if data else 503, "image/jpeg", data or b"")
            else:
                self._send(404, "text/plain", b"not found")

        def _send(self, code, ctype, body):
            try:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    return Handler


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--host", default="192.168.2.2", help="kit IP or hostname")
    ap.add_argument("--port", type=int, default=8765, help="local web port")
    ap.add_argument("--voxel", type=float, default=0.02, help="starting voxel edge in metres")
    ap.add_argument("--source", choices=("direct", "flowbit"), default="direct",
                    help="direct: our own streamer on the kit, with IMU (stops Determ's Flowbit client while running); "
                         "flowbit: Determ's RTSP stream, no IMU")
    a = ap.parse_args()
    if a.source == "direct":
        fusion = Fusion()
        stream = DirectStream(a.host, fusion)
        atexit.register(stream.close)

        def _term(*_):
            stream.rec.stop()
            raise SystemExit(0)

        signal.signal(signal.SIGTERM, _term)
    else:
        fusion, stream = None, Stream(f"rtsp://{a.host}:8554/RGBD")
    viewer = Viewer(stream, a.voxel, fusion)
    print(f"Viewer on http://127.0.0.1:{a.port}  (kit {a.host}, source {a.source})", flush=True)
    try:
        ThreadingHTTPServer(("127.0.0.1", a.port), make_handler(viewer)).serve_forever()
    except (KeyboardInterrupt, SystemExit):
        pass
