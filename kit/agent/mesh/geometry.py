"""The numpy-only parts of building a mesh on the kit: lens correction, depth clean-up, colour lookup, the mesh file.

The Mac tools use OpenCV for these. The kit has no OpenCV for Python, so they are written out here and checked against
OpenCV in the tests. Python 3.8, numpy."""
import os
import struct
from typing import List, Tuple

import numpy as np

GREY = (128, 128, 128)          # for surface the colour camera never saw


def rows(rec: str) -> List[Tuple[int, int, int, int, int]]:
    """frames.csv -> (index, time_us, depth_offset, depth_bytes, has_still) for every frame.

    A line that does not parse is skipped: a power cut leaves the last one half written."""
    out = []
    for line in open(os.path.join(rec, "frames.csv")).read().split()[1:]:
        try:
            p = [int(x) for x in line.split(",")]
        except ValueError:
            continue
        if len(p) == 4:
            p.append(1)                     # early recordings had a still on every frame
        if len(p) == 5:
            out.append(tuple(p))
    return out


def _distort(x, y, D):
    """OpenCV's rational lens model: ideal (pinhole) normalised coordinates -> where the real lens puts them."""
    k1, k2, p1, p2, k3, k4, k5, k6 = (list(D) + [0.0] * 8)[:8]
    r2 = x * x + y * y
    radial = (1 + r2 * (k1 + r2 * (k2 + r2 * k3))) / (1 + r2 * (k4 + r2 * (k5 + r2 * k6)))
    return (x * radial + 2 * p1 * x * y + p2 * (r2 + 2 * x * x),
            y * radial + p1 * (r2 + 2 * y * y) + 2 * p2 * x * y)


def undistort_map(K, D, w: int, h: int):
    """For every pixel of the corrected (pinhole) picture, where to read it from in the picture the lens made."""
    u, v = np.meshgrid(np.arange(w, dtype=np.float64), np.arange(h, dtype=np.float64))
    xd, yd = _distort((u - K[0][2]) / K[0][0], (v - K[1][2]) / K[1][1], D)
    return (xd * K[0][0] + K[0][2]).astype(np.float32), (yd * K[1][1] + K[1][2]).astype(np.float32)


def remap_nearest(img, mx, my):
    """Read `img` at (mx, my), nearest pixel; 0 where that falls outside."""
    xi, yi = np.rint(mx).astype(np.int64), np.rint(my).astype(np.int64)
    ok = (xi >= 0) & (xi < img.shape[1]) & (yi >= 0) & (yi < img.shape[0])
    out = np.zeros(mx.shape, img.dtype)
    out[ok] = img[yi[ok], xi[ok]]
    return out


def clean_depth(mm, zmax: float = 4.5):
    """Millimetres -> metres (float32), 0 = no reading. Far and near readings go, and so do the pixels beside a jump
    in depth: a time-of-flight camera invents "flying" points between a near edge and what is behind it."""
    d = mm.astype(np.float32)
    jump = np.zeros_like(d)
    dx, dy = np.abs(d[:, 1:] - d[:, :-1]), np.abs(d[1:, :] - d[:-1, :])
    jump[:, 1:] = dx
    jump[:, :-1] = np.maximum(jump[:, :-1], dx)
    jump[1:, :] = np.maximum(jump[1:, :], dy)
    jump[:-1, :] = np.maximum(jump[:-1, :], dy)
    bad = (jump > 0.02 * d + 8) | (d > zmax * 1000) | (d < 250)
    grown = bad.copy()                                  # one pixel wider all round
    grown[1:, :] |= bad[:-1, :]
    grown[:-1, :] |= bad[1:, :]
    grown[:, 1:] |= bad[:, :-1]
    grown[:, :-1] |= bad[:, 1:]
    grown[1:, 1:] |= bad[:-1, :-1]
    grown[:-1, :-1] |= bad[1:, 1:]
    grown[1:, :-1] |= bad[:-1, 1:]
    grown[:-1, 1:] |= bad[1:, :-1]
    d[grown] = 0
    return d / 1000.0


class ColourRegistration:
    """Which pixel of the colour picture shows each point the depth camera measured.

    `scale` is the size of the colour picture used relative to the full one (0.25 = decoded at a quarter size)."""

    def __init__(self, cal: dict, scale: float = 1.0):
        d, c, x = cal["depth"], cal["color"], cal["depth_to_color"]
        self.w, self.h = int(round(c["w"] * scale)), int(round(c["h"] * scale))
        self.K = np.array(c["K"], np.float64) * scale
        self.D = c["dist_opencv_k1k2p1p2k3k4k5k6"]
        self.R, self.t = np.array(x["R"], np.float64), np.array(x["T_mm"], np.float64) / 1000.0
        Kd = np.array(d["K"], np.float64)
        u, v = np.meshgrid(np.arange(d["w"], dtype=np.float64), np.arange(d["h"], dtype=np.float64))
        self.xg, self.yg = (u - Kd[0, 2]) / Kd[0, 0], (v - Kd[1, 2]) / Kd[1, 1]
        self._rays = None

    def pixels(self, points):
        """Depth-camera points (N x 3, metres) -> colour pixel u, v and whether the colour camera sees them."""
        p = points @ self.R.T + self.t
        z = np.where(p[:, 2] > 1e-6, p[:, 2], 1.0)
        xd, yd = _distort(p[:, 0] / z, p[:, 1] / z, self.D)
        u, v = xd * self.K[0, 0] + self.K[0, 2], yd * self.K[1, 1] + self.K[1, 2]
        ok = (p[:, 2] > 1e-6) & (u >= 0) & (u <= self.w - 1) & (v >= 0) & (v <= self.h - 1)
        return u, v, ok

    def colours(self, depth, picture):
        """A colour for every pixel of a corrected depth image (metres), from the colour picture taken with it.

        Done for the whole image at once in single precision: this runs for every frame fused, on the kit's processor."""
        if self._rays is None:              # each depth pixel's ray, already turned into the colour camera's axes
            rays = np.stack([self.xg, self.yg, np.ones_like(self.xg)], -1) @ self.R.T
            self._rays = [rays[..., k].astype(np.float32) for k in range(3)]
        z = depth.astype(np.float32, copy=False)
        t = self.t.astype(np.float32)
        pz = self._rays[2] * z + t[2]
        safe = np.where(pz > 1e-6, pz, np.float32(1))
        with np.errstate(invalid="ignore", over="ignore"):
            xd, yd = _distort((self._rays[0] * z + t[0]) / safe, (self._rays[1] * z + t[1]) / safe, [np.float32(k) for k in self.D])
        with np.errstate(invalid="ignore", over="ignore"):       # rays far outside the colour lens give huge numbers
            u = np.nan_to_num(xd * np.float32(self.K[0, 0]) + np.float32(self.K[0, 2]), nan=-1, posinf=-1, neginf=-1)
            v = np.nan_to_num(yd * np.float32(self.K[1, 1]) + np.float32(self.K[1, 2]), nan=-1, posinf=-1, neginf=-1)
        u = np.rint(np.clip(u, -1, self.w)).astype(np.int32)
        v = np.rint(np.clip(v, -1, self.h)).astype(np.int32)
        ok = (z > 0) & (pz > 1e-6) & (u >= 0) & (u < self.w) & (v >= 0) & (v < self.h)
        out = picture[np.clip(v, 0, self.h - 1), np.clip(u, 0, self.w - 1)]
        out[~ok] = GREY
        return out


def rigid(T):
    """The nearest true rotation-plus-shift to T. Poses are chained from frame to frame, and the tiny stretch each
    step leaves would otherwise build up over a long scan."""
    u, _, vt = np.linalg.svd(np.asarray(T, np.float64)[:3, :3])
    R = u @ vt
    if np.linalg.det(R) < 0:
        u[:, -1] *= -1
        R = u @ vt
    out = np.eye(4)
    out[:3, :3], out[:3, 3] = R, np.asarray(T)[:3, 3]
    return out


def frames_to_fuse(poses, ids, move=0.05, turn_deg=5.0, every=5):
    """The frames worth fusing: those where the camera moved or turned since the last one taken, and otherwise one in
    `every` so a held-still view still gets averaged. Fusing is the slow part of a build on the kit."""
    out, last, since = [], None, 0
    for i in ids:
        T = poses[i]
        since += 1
        if last is not None and since < every:
            cos = (np.trace(last[:3, :3].T @ T[:3, :3]) - 1) / 2
            if np.linalg.norm(T[:3, 3] - last[:3, 3]) < move and np.degrees(np.arccos(np.clip(cos, -1, 1))) < turn_deg:
                continue
        out.append(i)
        last, since = T, 0
    return out


def voxel_for(extent_m: float) -> float:
    """Surface resolution in metres: a centimetre for something up to 4 m across (an object, a corner, a small room),
    one and a half beyond. The finer grid costs twice the time and memory and, for a big room, is thinned away again."""
    return 0.01 if extent_m <= 4.0 else 0.015


def upright(vertices, up):
    """Turn the mesh so measured "up" is +y, centre it over the origin and stand it on y = 0. Returns (vertices, R)."""
    y = np.asarray(up, np.float64)
    y = y / np.linalg.norm(y)
    seed = np.array([1.0, 0.0, 0.0]) if abs(y[0]) < 0.9 else np.array([0.0, 0.0, 1.0])
    x = seed - y * (seed @ y)
    x /= np.linalg.norm(x)
    z = np.cross(x, y)
    R = np.stack([x, y, z])
    out = (np.asarray(vertices, np.float64) @ R.T)
    out[:, 0] -= out[:, 0].mean()
    out[:, 2] -= out[:, 2].mean()
    out[:, 1] -= out[:, 1].min()
    return out.astype(np.float32), R


def write_mesh(path: str, vertices, colours, triangles) -> None:
    """The file the phone reads: "DMS1", vertex count, triangle count (uint32 LE), then x y z float32 per vertex,
    r g b and a spare byte per vertex, then three uint32 vertex numbers per triangle."""
    v = np.ascontiguousarray(vertices, "<f4")
    rgba = np.zeros((len(v), 4), np.uint8)
    rgba[:, :3] = colours
    t = np.ascontiguousarray(triangles, "<u4")
    tmp = path + ".part"
    with open(tmp, "wb") as f:
        f.write(b"DMS1" + struct.pack("<II", len(v), len(t)))
        f.write(v.tobytes())
        f.write(rgba.tobytes())
        f.write(t.tobytes())
    os.replace(tmp, path)
