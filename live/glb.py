"""L-012: a textured mesh as one binary glTF 2.0 file (.glb). Written by hand: numpy only.

glTF is in metres with y up. The mesh here is z up, in metres (estimated) or, if the scale is not known, with its longest edge as in the other files; ``asset.extras`` says which. The material is
``KHR_materials_unlit`` (the light is already in the photos) with an ordinary one for viewers that do not know it."""

from __future__ import annotations

import json
import struct
from typing import Optional

import numpy as np

ZUP_TO_YUP = np.array([[1.0, 0, 0], [0, 0, 1], [0, -1, 0]])


def weld(T: np.ndarray, uv: np.ndarray) -> tuple:
    """Triangle corners with the same vertex and the same place in the texture become one. -> (vertex of each, uv of each, triangles)"""
    q = np.rint(uv * 65535).astype(np.int64)
    key = (T.ravel().astype(np.int64) << 32) | (q[:, 0] << 16) | q[:, 1]
    _, first, inv = np.unique(key, return_index=True, return_inverse=True)
    return T.ravel()[first], uv[first], inv.reshape(-1, 3)


def write(V: np.ndarray, T: np.ndarray, uv: Optional[np.ndarray], image: Optional[bytes], colors: Optional[np.ndarray] = None, extras: Optional[dict] = None, mime: str = "image/jpeg") -> bytes:
    """``V`` z up; ``uv`` (3 m, 2) per corner, v = 0 at the bottom (OBJ); ``image`` encoded. Without a texture: ``colors`` per vertex (sRGB uint8)."""
    attr, parts, views, acc = {}, [], [], []

    def add(a: np.ndarray, target: int, kind: str, comp: int, box: bool = False, normalized: bool = False) -> int:
        b = a.tobytes()
        views.append({"buffer": 0, "byteOffset": sum(map(len, parts)), "byteLength": len(b), "target": target})
        parts.append(b + b"\0" * (-len(b) % 4))
        o = {"bufferView": len(views) - 1, "componentType": comp, "count": len(a) if kind != "SCALAR" else a.size, "type": kind}
        if box:
            o.update(min=[float(x) for x in a.min(0)], max=[float(x) for x in a.max(0)])
        if normalized:
            o["normalized"] = True
        acc.append(o)
        return len(acc) - 1

    if uv is not None:
        i, t, F = weld(T, uv)
    else:
        i, F = np.arange(len(V)), T
    P = (V[i] @ ZUP_TO_YUP.T).astype("<f4")
    attr["POSITION"] = add(P, 34962, "VEC3", 5126, True)
    mat: dict = {"name": "scan", "pbrMetallicRoughness": {"metallicFactor": 0.0, "roughnessFactor": 1.0}, "extensions": {"KHR_materials_unlit": {}}, "doubleSided": True}
    doc = {"asset": {"version": "2.0", "generator": "PATCHWORK-LIVE", "extras": extras or {}}, "extensionsUsed": ["KHR_materials_unlit"], "scene": 0, "scenes": [{"nodes": [0]}],
           "nodes": [{"mesh": 0, "name": "scan"}]}
    if uv is not None:
        attr["TEXCOORD_0"] = add(np.stack([t[:, 0], 1 - t[:, 1]], 1).astype("<f4"), 34962, "VEC2", 5126)
    elif colors is not None:  # COLOR_0 is linear
        c = colors[i] / 255.0
        c = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
        attr["COLOR_0"] = add(np.concatenate([(c * 65535).round(), np.full((len(c), 1), 65535)], 1).astype("<u2"), 34962, "VEC4", 5123, normalized=True)
    idx = add(F.astype("<u4").reshape(-1), 34963, "SCALAR", 5125)
    if image is not None:
        views.append({"buffer": 0, "byteOffset": sum(map(len, parts)), "byteLength": len(image)})
        parts.append(image + b"\0" * (-len(image) % 4))
        doc.update(images=[{"bufferView": len(views) - 1, "mimeType": mime}], samplers=[{"magFilter": 9729, "minFilter": 9987, "wrapS": 33071, "wrapT": 33071}], textures=[{"source": 0, "sampler": 0}])
        mat["pbrMetallicRoughness"]["baseColorTexture"] = {"index": 0}
    body = b"".join(parts)
    doc.update(materials=[mat], meshes=[{"primitives": [{"attributes": attr, "indices": idx, "material": 0, "mode": 4}]}], accessors=acc, bufferViews=views, buffers=[{"byteLength": len(body)}])
    j = json.dumps(doc, separators=(",", ":"), allow_nan=False).encode()
    j += b" " * (-len(j) % 4)
    return struct.pack("<4sII", b"glTF", 2, 12 + 8 + len(j) + 8 + len(body)) + struct.pack("<I4s", len(j), b"JSON") + j + struct.pack("<I4s", len(body), b"BIN\0") + body


def read(b: bytes) -> dict:
    """What ``write`` wrote (for tests and for pictures): {"V" z up, "T", "uv" per vertex with v = 0 at the top, "image" bytes or None, "doc"}."""
    magic, ver, n = struct.unpack_from("<4sII", b)
    if magic != b"glTF" or ver != 2 or n != len(b):
        raise ValueError("not a glTF 2.0 binary")
    nj, kind = struct.unpack_from("<I4s", b, 12)
    doc = json.loads(b[20: 20 + nj])
    nb, kind2 = struct.unpack_from("<I4s", b, 20 + nj)
    if kind != b"JSON" or kind2 != b"BIN\0" or nb != doc["buffers"][0]["byteLength"]:
        raise ValueError("damaged")
    body = b[28 + nj:]
    dt, wide = {5126: "<f4", 5125: "<u4", 5123: "<u2"}, {"VEC3": 3, "VEC2": 2, "VEC4": 4, "SCALAR": 1}

    def get(i):
        a = doc["accessors"][i]
        v = doc["bufferViews"][a["bufferView"]]
        return np.frombuffer(body, dt[a["componentType"]], a["count"] * wide[a["type"]], v["byteOffset"]).reshape(-1, wide[a["type"]])

    p = doc["meshes"][0]["primitives"][0]
    im = None
    if doc.get("images"):
        v = doc["bufferViews"][doc["images"][0]["bufferView"]]
        im = body[v["byteOffset"]: v["byteOffset"] + v["byteLength"]]
    return {"V": get(p["attributes"]["POSITION"]).astype(float) @ ZUP_TO_YUP, "T": get(p["indices"]).reshape(-1, 3).astype(np.int64),
            "uv": get(p["attributes"]["TEXCOORD_0"]).astype(float) if "TEXCOORD_0" in p["attributes"] else None, "image": im, "doc": doc}
