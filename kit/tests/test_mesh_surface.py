"""Finding flat surfaces, marking their gaps, and writing the textured model file."""
import io
import json
import struct

import numpy as np
import pytest

o3d = pytest.importorskip("open3d")
Image = pytest.importorskip("PIL.Image")

from kit.agent.mesh import glb, surface, texture           # noqa: E402

UP = np.array([0.0, -1.0, 0.0])                             # the depth camera's y axis points down


def grid(a, b, step=0.02):
    u, v = np.meshgrid(np.arange(a[0], a[1], step), np.arange(b[0], b[1], step))
    return u.reshape(-1), v.reshape(-1)


def room(hole=None, door=None):
    """Points and normals of a floor (y = 1), a ceiling (y = -1.4) and a back wall (z = 3), each 3 m wide.
    `hole` and `door` are (x0, x1, y0, y1) rectangles left out of the wall."""
    x, z = grid((-1.5, 1.5), (0.5, 3.0))
    floor = np.stack([x, np.full_like(x, 1.0), z], 1)
    x, z = grid((-1.5, 1.5), (0.5, 1.5))                    # the camera only caught the near strip of the ceiling
    ceiling = np.stack([x, np.full_like(x, -1.4), z], 1)
    x, y = grid((-1.5, 1.5), (-1.4, 1.0))
    keep = np.ones(len(x), bool)
    for r in (hole, door):
        if r:
            keep &= ~((x > r[0]) & (x < r[1]) & (y > r[2]) & (y < r[3]))
    wall = np.stack([x[keep], y[keep], np.full(keep.sum(), 3.0)], 1)
    P = np.concatenate([floor, ceiling, wall])
    N = np.concatenate([np.tile([0, -1.0, 0], (len(floor), 1)), np.tile([0, 1.0, 0], (len(ceiling), 1)), np.tile([0, 0, -1.0], (len(wall), 1))])
    return P, N


def covered(patch, x, y, z):
    """Does any square of the patch contain the point?"""
    c = patch["V"].reshape(-1, 4, 3)
    return bool(((c.min(1) <= [x + 0.01, y + 0.01, z + 0.01]).all(1) & (c.max(1) >= [x - 0.01, y - 0.01, z - 0.01]).all(1)).any())


def test_close_gaps_fills_narrow_gaps_and_keeps_the_outline():
    m = np.zeros((40, 40), bool)
    m[5:15, 5:35] = m[20:30, 5:35] = True
    m[10, 10] = False
    out = surface.close_gaps(m, 3)
    assert out[15:20, 10:30].all() and out[10, 10], "a five-cell gap and a pinhole are filled"
    assert not out[4, 10] and not out[31, 10] and not out[10, 4] and not out[10, 36], "the outside edge stays put"
    assert not surface.close_gaps(m, 1)[17, 10], "too wide a gap for a small reach is left open"


def test_planes_finds_floor_ceiling_and_wall():
    P, N = room()
    found = surface.planes(P + np.random.default_rng(0).normal(0, 0.004, P.shape), N)
    axes = sorted(int(np.argmax(np.abs(n))) for n, d in found)
    assert axes == [1, 1, 2]
    for n, d in found:
        k = int(np.argmax(np.abs(n)))
        assert abs(abs(d) - {1: (1.0, 1.4), 2: (3.0,)}[k][0]) < 0.02 or (k == 1 and abs(abs(d) - 1.4) < 0.02)


def test_a_hole_in_a_wall_is_patched_but_a_doorway_the_camera_saw_through_is_not():
    hole, door = (-1.0, -0.6, -0.5, 0.0), (0.5, 0.9, -0.6, 1.0)          # both 40 cm wide
    P, N = room(hole, door)
    found = surface.planes(P, N)
    eye = np.array([0.0, 0.0, 1.0])
    x, y = grid((0.5, 0.9), (-0.6, 1.0))
    through = np.stack([x, y, np.full_like(x, 3.0)], 1)                   # where sight lines pass through the doorway
    sees = eye + (through - eye) * 1.5                                    # ...to the hallway they measured, behind the wall
    gaps = surface.patches(P, N, found, UP, [(eye, sees)])
    wall = [p for p in gaps if abs(p["facing"][2]) > 0.9]
    assert len(wall) == 1 and wall[0]["facing"][2] < 0, "the patch faces the room, as the wall does"
    assert covered(wall[0], -0.8, -0.25, 3.0), "the hole is closed"
    assert not covered(wall[0], 0.7, 0.2, 3.0), "the doorway stays open"
    assert wall[0]["kind"] == "wall" and 0.1 < wall[0]["area_m2"] < 0.3, "the 0.2 m2 hole, and nothing of the 0.64 m2 doorway"


def test_the_ceiling_is_completed_over_the_whole_room_but_a_table_is_not():
    P, N = room()
    x, z = grid((-0.4, 0.4), (1.0, 2.7))                                  # a table top, 1.36 m2, below the camera
    table = np.stack([x, np.full_like(x, 0.3), z], 1)
    P, N = np.concatenate([P, table]), np.concatenate([N, np.tile([0, -1.0, 0], (len(table), 1))])
    found = surface.planes(P, N, min_area=1.0)
    gaps = surface.patches(P, N, found, UP, [(np.array([0.0, 0.0, 1.0]), np.zeros((0, 3)))])
    kinds = {p["kind"]: p for p in gaps}
    assert "ceiling" in kinds and covered(kinds["ceiling"], 0.0, -1.4, 2.5) and kinds["ceiling"]["area_m2"] > 3.5
    assert kinds["ceiling"]["facing"][1] > 0.9, "a ceiling faces down into the room (y is down)"
    assert not any(covered(p, 1.2, 0.3, 2.0) for p in gaps), "the table top is not stretched across the room"


def test_flatten_presses_nearby_points_onto_the_plane_and_leaves_the_rest():
    found = [(np.array([0.0, 0.0, 1.0]), -3.0)]
    V = np.array([[0, 0, 3.02], [1, 0, 2.985], [0, 1, 3.2], [1, 1, 3.01]])
    N = np.array([[0, 0, -1.0], [0, 0, -1.0], [0, 0, -1.0], [1.0, 0, 0]])
    out = surface.flatten(V, N, found)
    assert out[:2, 2] == pytest.approx([3.0, 3.0]) and out[:2, :2] == pytest.approx(V[:2, :2])
    assert out[2] == pytest.approx(V[2]) and out[3] == pytest.approx(V[3]), "too far, or facing another way: untouched"


def test_patches_fused_into_a_volume_come_out_as_surface():
    P, N = room(hole=(-0.5, 0.5, -0.6, 0.4))
    found = surface.planes(P, N)
    gaps = [p for p in surface.patches(P, N, found, UP, gap=1.2) if abs(p["facing"][2]) > 0.9]
    vol = o3d.pipelines.integration.ScalableTSDFVolume(voxel_length=0.02, sdf_trunc=0.06,
                                                       color_type=o3d.pipelines.integration.TSDFVolumeColorType.RGB8)
    K = np.array([[505.0, 0, 320.0], [0, 505.0, 288.0], [0, 0, 1]])
    assert surface.fuse_patches(vol, gaps, K, 640, 576) >= 1
    v = np.asarray(vol.extract_triangle_mesh().vertices)
    middle = v[(np.abs(v[:, 0]) < 0.3) & (np.abs(v[:, 1] + 0.1) < 0.3)]
    assert len(middle) > 200 and np.abs(middle[:, 2] - 3.0).max() < 0.02, "the hole now has surface, on the wall's plane"


def test_glb_file_holds_the_mesh_and_its_picture(tmp_path):
    V = np.array([[0, 0, 0], [1, 0, 0], [0, 2, 0], [1, 2, 0]], np.float32)
    F = np.array([[0, 1, 2], [2, 1, 3]])
    uv = np.array([[0, 1], [1, 1], [0, 0], [1, 0]], np.float32)
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (200, 30, 30)).save(buf, "JPEG")
    path = str(tmp_path / "m.glb")
    glb.write(path, V, F, uv, buf.getvalue())
    raw = open(path, "rb").read()
    assert struct.unpack("<III", raw[:12]) == (0x46546C67, 2, len(raw)) and len(raw) % 4 == 0
    n, kind = struct.unpack("<II", raw[12:20])
    doc = json.loads(raw[20:20 + n])
    m, kind2 = struct.unpack("<II", raw[20 + n:28 + n])
    blob = raw[28 + n:]
    assert (kind, kind2) == (0x4E4F534A, 0x004E4942) and m == len(blob) == doc["buffers"][0]["byteLength"]
    acc, views = doc["accessors"], doc["bufferViews"]
    assert np.frombuffer(blob, "<u4", 6, views[acc[0]["bufferView"]]["byteOffset"]).tolist() == [0, 1, 2, 2, 1, 3]
    assert np.frombuffer(blob, "<f4", 12, views[acc[1]["bufferView"]]["byteOffset"]).reshape(4, 3) == pytest.approx(V)
    assert acc[1]["min"] == [0, 0, 0] and acc[1]["max"] == [1, 2, 0]
    iv = views[doc["images"][0]["bufferView"]]
    assert blob[iv["byteOffset"]:iv["byteOffset"] + iv["byteLength"]] == buf.getvalue()
    assert doc["materials"][0]["extensions"] == {"KHR_materials_unlit": {}}, "shown as photographed, without added lighting"


def test_texture_size_follows_the_surface_area():
    assert texture.size_for(0.5, most=8192) == 2048 and texture.size_for(12, most=8192) == 4096 and texture.size_for(80, most=8192) == 8192
    assert texture.size_for(5000, most=8192) == 8192, "never larger than asked"


def test_a_machine_with_little_memory_gets_a_smaller_texture(monkeypatch):
    monkeypatch.setattr(texture, "memory_gb", lambda: 6.8)
    assert texture.size_for(80) == 4096, "the kit cannot hold an 8192 texture while painting it"
    monkeypatch.setattr(texture, "memory_gb", lambda: 32.0)
    assert texture.size_for(80) == 8192


def test_texture_layout_gives_every_triangle_its_own_place():
    mesh = o3d.geometry.TriangleMesh.create_box(1.0, 1.0, 1.0)
    mesh.compute_vertex_normals()
    V, F, uv, source = texture.layout(mesh, 256)
    assert len(F) == 12 and uv.min() >= 0 and uv.max() <= 1 and (np.asarray(mesh.vertices)[source] == V).all()
    rows, cols, pos, nrm, col = texture.texels(V, np.asarray(mesh.vertex_normals)[source], F, uv, 256)
    assert len(pos) > 256 * 256 * 0.2 and col is None
    assert pos.min() > -1e-3 and pos.max() < 1 + 1e-3 and (np.abs(pos - 0.5).max(1) > 0.5 - 1e-3).all(), "every pixel lies on the box"


def test_unpainted_texture_pixels_take_the_colour_around_them():
    tex = np.zeros((64, 64, 3), np.uint8)
    known = np.zeros((64, 64), bool)
    tex[:32, :32], known[:32, :32] = (200, 100, 50), True
    tex[40:, 40:], known[40:, 40:] = (10, 20, 30), True
    texture.fill(tex, known)
    assert tex[33, 10].tolist() == [200, 100, 50] and tex[38, 60].tolist() == [10, 20, 30], "grown outward from each patch"
    assert (tex.reshape(-1, 3).max(1) > 0).all(), "nothing is left black"
