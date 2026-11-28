"""Paint a surface from the recording's colour stills, giving one photo texture for the whole model.

  1. lay the surface out flat (a texture atlas)                                           layout()
  2. work out which point of the surface each pixel of the texture shows                  texels()
  3. for every still, colour the pixels whose surface point that still really saw        paint()
     "really saw" is checked against the finished surface itself (drawn from the still's viewpoint), so parts of
     the surface the depth camera never measured, but the photo shows, are painted too
  4. give the few pixels no still saw the colour of their surroundings                    fill()

Stills are blended with a strong preference for sharp, close, head-on ones. Painting runs on the graphics chip when
torch can see one, and falls back to the processor. Needs torch; everything else is numpy, Open3D and Pillow."""
import io
import os

import numpy as np
import open3d as o3d
from PIL import Image

CHUNK = 3_000_000        # surface points handled at a time: keeps memory flat on the kit


class TextureUnavailable(Exception):
    """This machine cannot paint textures (no torch). The builder then keeps the colour-per-corner model."""


def memory_gb():
    """How much memory this machine has, in GB (0 when it cannot be told)."""
    try:
        return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 1e9
    except (ValueError, OSError, AttributeError):
        return 0.0


def size_for(area_m2, texel=0.0012, least=2048, most=None):
    """Texture width in pixels: enough for about `texel` metres per pixel over the surface, as a power of two.
    An 8192 texture takes about 5 GB to paint, which the kit (7 GB for everything) does not have: it stops at 4096."""
    if most is None:
        most = 8192 if memory_gb() >= 12 else 4096
    need = np.sqrt(max(area_m2, 0.01) / 0.6) / texel          # an atlas ends up roughly 60% full
    return int(np.clip(2 ** int(np.ceil(np.log2(need))), least, most))


def layout(mesh, size):
    """Texture coordinates for an Open3D mesh. Returns (vertices, triangles, uv, source vertex per new vertex): a
    vertex on a seam appears once per side, with its own place in the texture. uv is in pixels / size, origin top-left."""
    t = o3d.t.geometry.TriangleMesh.from_legacy(mesh)
    t.compute_uvatlas(size=size, gutter=3.0, max_stretch=0.2, parallel_partitions=max(1, min(8, os.cpu_count() or 1)))
    F = np.asarray(mesh.triangles)
    uv = t.triangle.texture_uvs.numpy().reshape(-1, 2).astype(np.float32)
    key = np.concatenate([F.reshape(-1, 1).astype(np.int64), np.round(uv * size * 4).astype(np.int64)], 1)
    _, first, inverse = np.unique(key, axis=0, return_index=True, return_inverse=True)
    source = F.reshape(-1)[first]
    return np.asarray(mesh.vertices)[source], inverse.reshape(-1, 3).astype(np.uint32), uv[first], source


def texels(V, N, F, uv, size, C=None):
    """For every texture pixel that lies on the surface: its row, column, 3D position, surface direction and, when
    the corners have colours C (0..1), the colour between them."""
    flat = np.concatenate([uv * size, np.zeros((len(uv), 1), np.float32)], 1).astype(np.float32)
    scene = o3d.t.geometry.RaycastingScene()
    scene.add_triangles(o3d.core.Tensor(flat), o3d.core.Tensor(np.ascontiguousarray(F, np.uint32)))
    rows, cols, pos, nrm, col = [], [], [], [], []
    band = max(1, CHUNK // size)
    for r0 in range(0, size, band):
        r = np.arange(r0, min(size, r0 + band), dtype=np.float32)
        c = np.arange(size, dtype=np.float32)
        cc, rr = np.meshgrid(c + 0.5, r + 0.5)
        rays = np.stack([cc, rr, np.full_like(cc, 1.0), np.zeros_like(cc), np.zeros_like(cc), np.full_like(cc, -1.0)], 2).reshape(-1, 6)
        ans = scene.cast_rays(o3d.core.Tensor(rays))
        hit = np.isfinite(ans["t_hit"].numpy())
        tri = F[ans["primitive_ids"].numpy()[hit]]
        b = ans["primitive_uvs"].numpy()[hit]
        w = np.stack([1 - b[:, 0] - b[:, 1], b[:, 0], b[:, 1]], 1).astype(np.float32)
        pos.append((V[tri].astype(np.float32) * w[:, :, None]).sum(1))
        n = (N[tri].astype(np.float32) * w[:, :, None]).sum(1)
        nrm.append(n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-9))
        if C is not None:
            col.append(((C[tri].astype(np.float32) * w[:, :, None]).sum(1) * 255).astype(np.uint8))
        rows.append(rr.reshape(-1)[hit].astype(np.int32))
        cols.append(cc.reshape(-1)[hit].astype(np.int32))
    return np.concatenate(rows), np.concatenate(cols), np.concatenate(pos), np.concatenate(nrm), (np.concatenate(col) if C is not None else None)


def sharpness(path):
    """How crisp a still is: the spread of its second differences, on a quarter-size grey copy."""
    im = Image.open(path)
    im.draft("L", (960, 540))
    a = np.asarray(im.convert("L"), np.float32)
    return float((a[1:-1, 1:-1] * 4 - a[:-2, 1:-1] - a[2:, 1:-1] - a[1:-1, :-2] - a[1:-1, 2:]).var())


def paint(rec, cal, poses, pos, nrm, V, F, power=4.0, rounds=2, log=lambda m: None, progress=lambda f: None):
    """Colour (0..255, float) and a seen flag for each surface point in `pos`, from the stills in `poses`
    ({frame number: depth camera -> world 4x4}). V, F: the surface, used to tell what each still really saw.

    With rounds=2 the stills are gone through twice. The second time, a still's colour for a point counts for little
    when it is far from what the stills agreed on the first time: that is how something the depth camera could not
    measure (a black chair, say), and which so is not in the surface, is kept from being painted onto the wall behind."""
    try:
        import torch
    except ImportError as e:
        raise TextureUnavailable("torch is not installed") from e
    dev = torch.device("cuda" if torch.cuda.is_available() else "mps" if torch.backends.mps.is_available() else "cpu")
    if dev.type == "mps":
        torch.set_num_threads(1)      # on a Mac, torch and Open3D each bring a thread library and can lock up together
    cc = cal["color"]
    Kc, D, cw, ch = np.array(cc["K"]), cc["dist_opencv_k1k2p1p2k3k4k5k6"], cc["w"], cc["h"]
    k1, k2, p1, p2, k3, k4, k5, k6 = D
    Rdc, tdc = np.array(cal["depth_to_color"]["R"]), np.array(cal["depth_to_color"]["T_mm"]) / 1000.0
    # a small plain-pinhole view from the colour camera, to draw the surface into: 1/6 of the still's size
    vw, vh, s = cw // 6, ch // 6, 1 / 6.0
    u, v = np.meshgrid((np.arange(vw, dtype=np.float32) + 0.5) / s, (np.arange(vh, dtype=np.float32) + 0.5) / s)
    cam_rays = np.stack([(u - Kc[0, 2]) / Kc[0, 0], (v - Kc[1, 2]) / Kc[1, 1], np.ones_like(u)], 2).reshape(-1, 3)
    scene = o3d.t.geometry.RaycastingScene()
    scene.add_triangles(o3d.core.Tensor(np.asarray(V, np.float32)), o3d.core.Tensor(np.asarray(F, np.uint32)))

    stills = sorted(poses)
    sharp = {i: sharpness(os.path.join(rec, "color", "%06d.jpg" % i)) for i in stills}
    top = float(np.percentile(list(sharp.values()), 90)) or 1.0
    Pt, Nt = torch.from_numpy(pos), torch.from_numpy(nrm)        # kept in ordinary memory; pieces visit the graphics chip
    acc, wsum = torch.zeros((len(pos), 3)), torch.zeros(len(pos))
    # sort the surface points into 25 cm cells, so a still only looks at the cells in front of it
    lo = np.floor(pos.min(0) / 0.25)
    key = np.empty(len(pos), np.int64)
    for c0 in range(0, len(pos), CHUNK):
        cell = (np.floor(pos[c0:c0 + CHUNK] / 0.25) - lo).astype(np.int64)
        key[c0:c0 + CHUNK] = (cell[:, 0] * 4096 + cell[:, 1]) * 4096 + cell[:, 2]
    order = np.argsort(key, kind="stable")
    _, start, count = np.unique(key[order], return_index=True, return_counts=True)
    centre = np.stack([np.add.reduceat(pos[order, k], start) / count for k in range(3)], 1)
    order_t = torch.from_numpy(order)
    del key
    Rdc_t = torch.tensor(Rdc, dtype=torch.float32, device=dev)
    tdc_t = torch.tensor(tdc, dtype=torch.float32, device=dev)
    agreed = None
    for done in range(rounds):
        if done:
            agreed = acc / torch.clamp(wsum, min=1e-30)[:, None]
            acc, wsum = torch.zeros((len(pos), 3)), torch.zeros(len(pos))
        for n, i in enumerate(stills):
            T = poses[i]
            Rwc, twc = T[:3, :3] @ Rdc.T, T[:3, 3] - T[:3, :3] @ Rdc.T @ tdc          # colour camera -> world
            world = (cam_rays @ Rwc.T).astype(np.float32)
            rays = np.concatenate([np.broadcast_to(twc.astype(np.float32), world.shape), world], 1)
            t = scene.cast_rays(o3d.core.Tensor(np.ascontiguousarray(rays)))["t_hit"].numpy().reshape(vh, vw)
            drawn = torch.from_numpy(np.where(np.isfinite(t), t, 0.0).astype(np.float32)).to(dev)   # rays have z = 1: t is depth
            cd = (centre - T[:3, 3]) @ T[:3, :3]
            near = (cd[:, 2] > -0.3) & (np.abs(cd[:, 0]) < 1.2 * cd[:, 2] + 0.5) & (np.abs(cd[:, 1]) < 1.2 * cd[:, 2] + 0.5) & (cd[:, 2] < 9.0)
            if not near.any():
                continue
            img = np.asarray(Image.open(os.path.join(rec, "color", "%06d.jpg" % i)).convert("RGB"))
            img_t = torch.from_numpy(img.copy()).to(dev).permute(2, 0, 1)[None].float()
            Rwd = torch.tensor(T[:3, :3], dtype=torch.float32, device=dev)
            twd = torch.tensor(T[:3, 3], dtype=torch.float32, device=dev)
            quality = 0.1 + 0.9 * min(sharp[i] / top, 1.0)       # a soft still counts for little, never for nothing
            sel = torch.cat([order_t[a:a + c] for a, c in zip(start[near], count[near])])
            for s0 in range(0, len(sel), CHUNK):
                part = sel[s0:s0 + CHUNK]
                Nd = Nt[part].to(dev)
                Xc = ((Pt[part].to(dev) - twd) @ Rwd) @ Rdc_t.T + tdc_t              # in the colour camera's axes
                z = Xc[:, 2]
                x, y = Xc[:, 0] / z, Xc[:, 1] / z
                iu, iv = (x * Kc[0, 0] + Kc[0, 2]) * s, (y * Kc[1, 1] + Kc[1, 2]) * s
                ok = (z > 0.25) & (iu >= 0) & (iu < vw) & (iv >= 0) & (iv < vh)
                idx = torch.nonzero(ok)[:, 0]
                if len(idx) == 0:
                    continue
                x, y, z = x[idx], y[idx], z[idx]
                there = drawn[iv[idx].long(), iu[idx].long()]
                vis = (there > 0) & (torch.abs(there - z) < 0.03 + 0.015 * z)        # nothing else is in front of it
                idx, x, y, z = idx[vis], x[vis], y[vis], z[vis]
                r2 = x * x + y * y
                rad = (1 + k1 * r2 + k2 * r2 ** 2 + k3 * r2 ** 3) / (1 + k4 * r2 + k5 * r2 ** 2 + k6 * r2 ** 3)
                pu = (x * rad + 2 * p1 * x * y + p2 * (r2 + 2 * x * x)) * Kc[0, 0] + Kc[0, 2]
                pv = (y * rad + p1 * (r2 + 2 * y * y) + 2 * p2 * x * y) * Kc[1, 1] + Kc[1, 2]
                view = -Xc[idx] / torch.linalg.norm(Xc[idx], dim=1, keepdim=True)
                facing = (((Nd[idx] @ Rwd) @ Rdc_t.T) * view).sum(1)
                edge = torch.minimum(torch.minimum(pu, cw - 1 - pu) / cw, torch.minimum(pv, ch - 1 - pv) / ch)
                ok = (edge > 0.01) & (facing > 0.2)
                idx, pu, pv, facing, edge, z = idx[ok], pu[ok], pv[ok], facing[ok], edge[ok], z[ok]
                if len(idx) == 0:
                    continue
                grid = torch.stack([pu / (cw - 1) * 2 - 1, pv / (ch - 1) * 2 - 1], 1)[None, None]
                col = torch.nn.functional.grid_sample(img_t, grid, mode="bilinear", align_corners=True)[0, :, 0].T
                w = (facing ** 2 / z ** 2 * torch.clamp(edge * 12, max=1.0) * quality) ** power
                if agreed is not None:
                    off = torch.linalg.norm(col - agreed[part[idx.cpu()]].to(dev), dim=1)
                    w = w * torch.exp(-(off / 35.0) ** 2) + 1e-30
                tgt = part[idx.cpu()]
                acc[tgt] += (col * w[:, None]).cpu()
                wsum[tgt] += w.cpu()
            del sel, img_t, drawn
            if dev.type == "mps":
                torch.mps.empty_cache()
            progress((done * len(stills) + n + 1) / (rounds * len(stills)))
    seen = (wsum > 1e-25).numpy()
    rgb = (acc / torch.clamp(wsum, min=1e-30)[:, None]).clamp(0, 255).numpy()
    log("painted %.0f%% of the surface from %d stills on %s" % (seen.mean() * 100, len(stills), dev))
    return rgb, seen


def tone(rgb, target=235.0, most=1.6):
    """One brightness gain for the whole texture, so its highlights sit near white. The kit's stills are exposed
    for the lamps and windows, which leaves a room looking dim next to a phone's processed photos."""
    if not len(rgb):
        return 1.0
    peak = rgb[::max(1, len(rgb) // 2_000_000)].max(1)      # the strongest channel, so no colour is pushed past white
    return float(np.clip(target / max(np.percentile(peak, 97), 1.0), 1.0, most))


def _blur3(a):
    p = np.pad(a, 1)
    return (p[:-2, :-2] + p[:-2, 1:-1] + p[:-2, 2:] + p[1:-1, :-2] + p[1:-1, 1:-1] + p[1:-1, 2:] + p[2:, :-2] + p[2:, 1:-1] + p[2:, 2:])


def fill(tex, known, rounds=6):
    """Give unpainted texture pixels a colour: first by growing colours a few pixels outward (this hides the seams
    between patches), then, for larger unseen areas, the average colour of that part of the picture. In place."""
    known = known.astype(np.float32)
    for _ in range(rounds):
        den = _blur3(known)
        new = (known == 0) & (den > 0)
        if not new.any():
            break
        for c in range(3):
            tex[:, :, c][new] = np.clip(_blur3(tex[:, :, c] * known)[new] / den[new], 0, 255)
        known[new] = 1
    S = tex.shape[0]
    base = known.copy()
    for f in (8, 32, 128, S):
        if not (known == 0).any():
            break
        ks = base.reshape(S // f, f, S // f, f).mean((1, 3))
        new = (known == 0) & np.repeat(np.repeat(ks > 0.01, f, 0), f, 1)
        for c in range(3):
            cs = (tex[:, :, c] * base).reshape(S // f, f, S // f, f).mean((1, 3)) / np.maximum(ks, 1e-6)
            tex[:, :, c][new] = np.clip(np.repeat(np.repeat(cs, f, 0), f, 1)[new], 0, 255)
        known[new] = 1
    return tex


def build(mesh, rec, cal, poses, size=None, quality=90, log=lambda m: None, progress=lambda f: None):
    """Texture an Open3D mesh (with vertex normals). Returns (vertices, triangles, uv, normals, jpeg bytes, info)."""
    size = size or size_for(mesh.get_surface_area())
    V, F, uv, source = layout(mesh, size)
    N = np.asarray(mesh.vertex_normals)[source]
    log("texture %d x %d, %d triangles" % (size, size, len(F)))
    C = np.asarray(mesh.vertex_colors)[source] if mesh.has_vertex_colors() else None
    rows, cols, pos, nrm, base = texels(V, N, F, uv, size, C)
    rgb, seen = paint(rec, cal, poses, pos, nrm, V, F, log=log, progress=progress)
    gain = tone(rgb[seen])
    tex = np.zeros((size, size, 3), np.uint8)
    known = np.zeros((size, size), bool)
    if base is not None:                                   # what no still saw keeps the colour the fusion gave it
        tex[rows, cols] = np.clip(base * gain, 0, 255)
        known[rows, cols] = True
    tex[rows[seen], cols[seen]] = np.clip(rgb[seen] * gain, 0, 255).astype(np.uint8)
    known[rows[seen], cols[seen]] = True
    area = float(mesh.get_surface_area())
    info = {"texture_px": size, "texel_mm": round(float(np.sqrt(area / max(len(pos), 1)) * 1000), 2),
            "painted_pct": round(float(seen.mean() * 100), 1), "stills": len(poses)}
    del rows, cols, pos, nrm, rgb, seen, base
    fill(tex, known)
    buf = io.BytesIO()
    Image.fromarray(tex).save(buf, "JPEG", quality=quality)
    return V, F, uv, N, buf.getvalue(), info
