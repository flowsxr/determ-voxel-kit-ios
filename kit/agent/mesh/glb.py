"""Write a textured model as a .glb file (glTF 2.0 binary): one mesh, one JPEG texture, no lighting needed.

Texture coordinates are given as the viewer wants them: (0, 0) is the top-left corner of the picture."""
import json
import struct

import numpy as np


def _pad(b, fill=b"\x00"):
    return b + fill * ((4 - len(b) % 4) % 4)


def write(path, vertices, triangles, uv, jpeg, normals=None):
    """vertices (n, 3) metres, y up; triangles (m, 3) vertex numbers; uv (n, 2) in 0..1; jpeg: the texture's bytes."""
    v = np.ascontiguousarray(vertices, "<f4")
    t = np.ascontiguousarray(triangles, "<u4")
    st = np.ascontiguousarray(uv, "<f4")
    parts, views, accessors = [], [], []

    def add(data, target=None):
        offset = sum(len(p) for p in parts)
        parts.append(_pad(data))
        view = {"buffer": 0, "byteOffset": offset, "byteLength": len(data)}
        if target:
            view["target"] = target
        views.append(view)
        return len(views) - 1

    accessors.append({"bufferView": add(t.tobytes(), 34963), "componentType": 5125, "count": int(t.size), "type": "SCALAR"})
    accessors.append({"bufferView": add(v.tobytes(), 34962), "componentType": 5126, "count": len(v), "type": "VEC3",
                      "min": v.min(0).tolist(), "max": v.max(0).tolist()})
    accessors.append({"bufferView": add(st.tobytes(), 34962), "componentType": 5126, "count": len(st), "type": "VEC2"})
    attributes = {"POSITION": 1, "TEXCOORD_0": 2}
    if normals is not None:
        accessors.append({"bufferView": add(np.ascontiguousarray(normals, "<f4").tobytes(), 34962), "componentType": 5126,
                          "count": len(v), "type": "VEC3"})
        attributes["NORMAL"] = 3
    image_view = add(bytes(jpeg))
    doc = {
        "asset": {"version": "2.0", "generator": "Determ Scan"},
        "extensionsUsed": ["KHR_materials_unlit"],
        "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0}],
        "meshes": [{"primitives": [{"attributes": attributes, "indices": 0, "material": 0}]}],
        "materials": [{"pbrMetallicRoughness": {"baseColorTexture": {"index": 0}, "metallicFactor": 0.0, "roughnessFactor": 1.0},
                       "extensions": {"KHR_materials_unlit": {}}, "doubleSided": False}],
        "textures": [{"source": 0, "sampler": 0}],
        "samplers": [{"magFilter": 9729, "minFilter": 9987, "wrapS": 33071, "wrapT": 33071}],
        "images": [{"bufferView": image_view, "mimeType": "image/jpeg"}],
        "accessors": accessors, "bufferViews": views, "buffers": [{"byteLength": sum(len(p) for p in parts)}],
    }
    text = _pad(json.dumps(doc, separators=(",", ":")).encode(), b" ")
    blob = b"".join(parts)
    tmp = path + ".part"
    with open(tmp, "wb") as f:
        f.write(struct.pack("<III", 0x46546C67, 2, 12 + 8 + len(text) + 8 + len(blob)))
        f.write(struct.pack("<II", len(text), 0x4E4F534A) + text)
        f.write(struct.pack("<II", len(blob), 0x004E4942) + blob)
    import os
    os.replace(tmp, path)
