"""Close the gaps a depth camera leaves in flat surfaces, and flatten those surfaces.

A time-of-flight camera returns nothing for surfaces that are too far, too dark or seen at a shallow angle, so the
fused model has holes in floors, ceilings and walls. Those are flat, so what is missing can be put back:
  1. find the big flat surfaces in a first, coarse model                                   planes()
  2. on each, mark the cells that are missing but belong to it                             patches()
       walls and other planes: gaps up to `gap` metres wide between measured parts
       floor and ceiling (the lowest and highest level planes): everything inside the outline of the room
     and drop any marked cell a camera demonstrably saw through (a doorway, an open window)
  3. the builder then fuses these patches in together with the measured depth (build.py), which gives one
     connected surface, and presses the result flat                                        flatten()

Python 3.8, numpy, Open3D (processor only)."""
import numpy as np
import open3d as o3d

CELL = 0.03          # patches are laid out on a grid of this size, in metres


def planes(points, normals, min_area=1.5, tol=0.025, most=12, seed=1):
    """The big flat surfaces among `points`: a list of (unit normal n, offset d) with n.p + d = 0, largest first.
    `min_area` is in square metres, judged from how many 5 cm cells the plane's points fill."""
    pc = o3d.geometry.PointCloud(o3d.utility.Vector3dVector(np.asarray(points, np.float64)))
    pc.normals = o3d.utility.Vector3dVector(np.asarray(normals, np.float64))
    pc = pc.voxel_down_sample(0.05)
    found = []
    o3d.utility.random.seed(seed)
    for _ in range(most):
        if len(pc.points) < min_area / 0.0025:
            break
        (a, b, c, d), inl = pc.segment_plane(distance_threshold=tol, ransac_n=3, num_iterations=400)
        n = np.array([a, b, c])
        scale = np.linalg.norm(n)
        n, d = n / scale, d / scale
        inl = np.asarray(inl)
        agree = np.abs(np.asarray(pc.normals)[inl] @ n) > 0.85      # lying in the plane but facing elsewhere: not part of it
        if agree.sum() * 0.0025 >= min_area:
            found.append((n, float(d)))
        pc = pc.select_by_index(inl[agree].tolist() if agree.sum() * 0.0025 >= min_area else inl.tolist(), invert=True)
    return found


def flatten(vertices, normals, found, tol=0.03):
    """Press each vertex that lies within `tol` of a plane, and faces the way the plane does, onto that plane."""
    V = np.array(vertices, np.float64)
    N = np.asarray(normals, np.float64)
    best = np.full(len(V), tol)
    out = V.copy()
    for n, d in found:
        dist = V @ n + d
        take = (np.abs(dist) < best) & (np.abs(N @ n) > 0.8)
        out[take] = V[take] - dist[take, None] * n
        best[take] = np.abs(dist[take])
    return out


def _box(mask, r):
    """How many set cells lie in the (2r+1) square around each cell."""
    p = np.pad(mask.astype(np.int32), r + 1)
    c = p.cumsum(0).cumsum(1)
    k = 2 * r + 1
    return (c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k])[:mask.shape[0], :mask.shape[1]]


def close_gaps(mask, r):
    """Morphological closing with a square of half-width r cells: gaps narrower than about 2r cells are filled in,
    the outline is otherwise left where it was."""
    if r < 1:
        return mask.copy()
    grown = _box(mask, r) > 0
    padded = np.pad(grown, r, constant_values=True)      # beyond the edge counts as filled, so the edge is not eaten
    return (_box(padded, r) == (2 * r + 1) ** 2)[r:-r, r:-r]


def _basis(n):
    seed = np.array([1.0, 0.0, 0.0]) if abs(n[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    e1 = seed - n * (seed @ n)
    e1 /= np.linalg.norm(e1)
    return e1, np.cross(n, e1)


def patches(points, normals, found, up, views=(), gap=0.6, room=2.0, tol=0.03, colours=None):
    """The missing parts of the planes in `found`: one dict per plane that has any, with its squares as triangles
    (V, F), the way the surface faces, two directions along it, its area, and the usual colour of that plane
    (from `colours`, 0..1 per point, when given). `views` yields (camera position,
    points that camera measured), used to tell floor from furniture and to leave open what was seen through."""
    P, N = np.asarray(points, np.float64), np.asarray(normals, np.float64)
    up = np.asarray(up, np.float64) / np.linalg.norm(up)
    level = [k for k, (n, d) in enumerate(found) if abs(n @ up) > 0.9]
    height = {k: -found[k][1] * np.sign(found[k][0] @ up) for k in level}          # how high each level plane is
    views = list(views)
    eyes = [float(np.asarray(e) @ up) for e, _ in views]
    below = [k for k in level if not eyes or height[k] < min(eyes) - 0.4]           # a floor is well below the camera,
    above = [k for k in level if not eyes or height[k] > max(eyes) + 0.2]           # a ceiling above it; a bed is neither
    floor = min(below, key=lambda k: height[k]) if below else None
    ceiling = max(above, key=lambda k: height[k]) if above else None
    if floor == ceiling:
        ceiling = None
    out = []
    for k, (n, d) in enumerate(found):
        dist = P @ n + d
        on = (np.abs(dist) < tol) & (np.abs(N @ n) > 0.8)
        if on.sum() < 50:
            continue
        facing = n if np.median(N[on] @ n) > 0 else -n       # the side the measured surface shows
        e1, e2 = _basis(n)
        q = np.stack([P @ e1, P @ e2], 1)
        lo = q[on].min(0) - (room + 0.5)
        size = np.ceil((q[on].max(0) + (room + 0.5) - lo) / CELL).astype(int) + 1
        cover = np.zeros(size, bool)
        ij = ((q[on] - lo) / CELL).astype(int)
        cover[ij[:, 0], ij[:, 1]] = True
        cover = _box(cover, 1) > 0                           # points are a little sparser than the grid
        if k in (floor, ceiling):
            # the whole outline of the room, as seen from above: everything measured, at any height
            ij = ((q - lo) / CELL).astype(int)
            ok = (ij >= 0).all(1) & (ij < size).all(1)
            outline = np.zeros(size, bool)
            outline[ij[ok, 0], ij[ok, 1]] = True
            want = close_gaps(outline, int(round(room / 2 / CELL)))
        else:
            want = close_gaps(cover, int(round(gap / 2 / CELL)))
        fill = want & ~cover
        # leave open whatever a camera looked through: the sight line crosses the plane well before its measured point
        for eye, pts in views:
            se, sp = float(np.asarray(eye) @ n + d), np.asarray(pts, np.float64) @ n + d
            cross = (np.sign(se) != np.sign(sp)) & (np.abs(sp) > 0.10) & (abs(se) > 0.05)
            if not cross.any():
                continue
            t = se / (se - sp[cross])
            x = np.asarray(eye) + (np.asarray(pts, np.float64)[cross] - np.asarray(eye)) * t[:, None]
            ij = ((np.stack([x @ e1, x @ e2], 1) - lo) / CELL).astype(int)
            ok = (ij >= 0).all(1) & (ij < size).all(1)
            fill[ij[ok, 0], ij[ok, 1]] = False
        ci, cj = np.nonzero(fill)
        if not len(ci):
            continue
        # one square (two triangles) per cell; the builder re-meshes these, so nothing is shared between squares
        a, b = lo[0] + ci * CELL, lo[1] + cj * CELL
        corners = np.stack([np.stack([a, b], 1), np.stack([a + CELL, b], 1), np.stack([a + CELL, b + CELL], 1), np.stack([a, b + CELL], 1)], 1)
        V = corners[..., :1] * e1 + corners[..., 1:] * e2 - d * n
        idx = np.arange(len(ci))[:, None] * 4
        tri = np.concatenate([idx + [0, 1, 2], idx + [0, 2, 3]])
        if np.cross(e1, e2) @ facing < 0:
            tri = tri[:, ::-1]
        kind = "floor" if k == floor else "ceiling" if k == ceiling else "wall"
        colour = (128, 128, 128) if colours is None or not len(colours) else tuple(int(c) for c in np.median(np.asarray(colours)[on], 0) * 255)
        out.append({"V": V.reshape(-1, 3), "F": tri, "facing": facing, "e1": e1, "e2": e2, "kind": kind,
                    "area_m2": float(len(ci) * CELL * CELL), "colour": colour})
    return out


def fuse_patches(vol, found_patches, K, w, h, back=1.5, step=1.0):
    """Add the patches to the fusion volume `vol`, so they come out as part of the one surface. Each patch is looked
    at square-on by made-up cameras `back` metres in front of it, `step` metres apart, and what they see is fused
    like any measured frame (once, so wherever real measurements exist they outweigh it). Returns frames fused."""
    intr = o3d.camera.PinholeCameraIntrinsic(w, h, K[0, 0], K[1, 1], K[0, 2], K[1, 2])
    u, v = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
    rays_cam = np.stack([(u - K[0, 2]) / K[0, 0], (v - K[1, 2]) / K[1, 1], np.ones_like(u)], 2).reshape(-1, 3)
    done = 0
    for p in found_patches:
        flat = np.ascontiguousarray(np.broadcast_to(np.array(p["colour"], np.uint8), (h, w, 3)))
        scene = o3d.t.geometry.RaycastingScene()
        scene.add_triangles(o3d.core.Tensor(p["V"].astype(np.float32)), o3d.core.Tensor(p["F"].astype(np.uint32)))
        z, x = -p["facing"], p["e1"]
        y = np.cross(z, x)
        Rcw = np.stack([x, y, z], 1)                         # camera axes as columns: camera -> world
        centre = p["V"].mean(0)
        a, b = (p["V"] - centre) @ x, (p["V"] - centre) @ y
        for ca in np.arange(a.min() + step / 2, a.max() + step / 2, step):
            for cb in np.arange(b.min() + step / 2, b.max() + step / 2, step):
                eye = centre + ca * x + cb * y + back * p["facing"]
                world = (rays_cam @ Rcw.T).astype(np.float32)
                rays = np.concatenate([np.broadcast_to(eye.astype(np.float32), world.shape), world], 1)
                t = scene.cast_rays(o3d.core.Tensor(np.ascontiguousarray(rays)))["t_hit"].numpy()
                depth = np.where(np.isfinite(t), t, 0.0).reshape(h, w).astype(np.float32)   # rays have z = 1: t is depth
                if not (depth > 0).any():
                    continue
                T = np.eye(4)
                T[:3, :3], T[:3, 3] = Rcw, eye
                rgbd = o3d.geometry.RGBDImage.create_from_color_and_depth(o3d.geometry.Image(flat), o3d.geometry.Image(depth),
                                                                          depth_scale=1.0, depth_trunc=back + 1.0, convert_rgb_to_intensity=False)
                vol.integrate(rgbd, intr, np.linalg.inv(T))
                done += 1
    return done
