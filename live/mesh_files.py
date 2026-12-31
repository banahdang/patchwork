"""L-011: a mesh (``live.mesh``) as files: OBJ + MTL + texture, binary STL, a zip of the first three. And the process that makes them:

    python3 -m live.mesh_files <folder>      <folder>/in.npz (``live.mesh.collect``) + <folder>/job.json -> <folder>/out/

An own process: numpy work of some seconds must not hold up the server, and one that takes too long or too much memory can be ended.

* **Texture**: every pair of triangles gets a square tile of the atlas, filled from the three vertex colours of each. No unwrapping that could fail, no seams (every
  triangle has its own texels with a margin). It is baked from the vertex colours, never from a photo directly.
* **Vertex colours** are in the OBJ too (``v x y z r g b``, 0..1): MeshLab, Blender and others read them, the rest ignores them.
* **Units**: the files are in mm with z up. STL and OBJ do not carry a unit: slicers take mm.
"""

from __future__ import annotations

import io
import json
import sys
import zipfile
from pathlib import Path

import numpy as np

TEXTURE_MAX = 2048
TILE_MIN, TILE_MAX = 5, 32
MEMORY_LIMIT = 6 * 2 ** 30


def atlas(T: np.ndarray, C: np.ndarray, most: int = TEXTURE_MAX) -> tuple:
    """-> (picture (S, S, 3) uint8, uv (3 m, 2) in the order of the triangles' corners). OBJ: v = 0 is the bottom row."""
    m = len(T)
    per = int(np.ceil(np.sqrt((m + 1) // 2)))
    s = int(np.clip(most // per, TILE_MIN, TILE_MAX))
    if per * s > 2 * most:
        raise ValueError("too many triangles for the texture")
    size, L = per * s, s - 3
    y, x = np.mgrid[0:s, 0:s]
    c = C[T].astype(np.float32)  # (m, 3, 3)
    tiles = np.zeros(((m + 1) // 2, s, s, 3), np.float32)
    low = x + y < s
    for half in (0, 1):
        q = c[half::2]
        a, b = (x, y) if half == 0 else (s - 1 - x, s - 1 - y)
        pic = q[:, 0][:, None, None] + (a / L)[..., None] * (q[:, 1] - q[:, 0])[:, None, None] + (b / L)[..., None] * (q[:, 2] - q[:, 0])[:, None, None]
        k = low if half == 0 else ~low
        tiles[: len(q)][:, k] = pic[:, k]
    if m % 2:
        tiles[-1][~low] = c[-1].mean(0)
    full = np.zeros((per * per, s, s, 3), np.uint8)
    full[: len(tiles)] = tiles.round().clip(0, 255).astype(np.uint8)
    img = full.reshape(per, per, s, s, 3).transpose(0, 2, 1, 3, 4).reshape(size, size, 3)
    i = np.arange(m)
    ox, oy, odd = (i // 2 % per) * s, (i // 2 // per) * s, (i % 2 == 1)[:, None]
    dx, dy = np.array([0, L, 0]), np.array([0, 0, L])
    px = ox[:, None] + np.where(odd, s - 1 - dx, dx) + 0.5
    py = oy[:, None] + np.where(odd, s - 1 - dy, dy) + 0.5
    return img, np.stack([px / size, 1.0 - py / size], -1).reshape(-1, 2)


def obj(V: np.ndarray, T: np.ndarray, C: np.ndarray, uv: np.ndarray, mtl: str, comments: list) -> bytes:
    m = len(T)
    head = "".join(f"# {c}\n" for c in comments) + f"mtllib {mtl}\n"
    vs = ("v %.4f %.4f %.4f %.3f %.3f %.3f\n" * len(V)) % tuple(np.concatenate([V, C / 255.0], 1).ravel().tolist())
    vt = ("vt %.5f %.5f\n" * (3 * m)) % tuple(uv.ravel().tolist())
    k = np.arange(3 * m).reshape(m, 3) + 1
    fs = ("f %d/%d %d/%d %d/%d\n" * m) % tuple(np.stack([T + 1, k], -1).reshape(m, 6).ravel().tolist())
    return (head + vs + vt + "o scan\nusemtl scan\n" + fs).encode("ascii")


def mtl(texture: str, note: str) -> bytes:
    return f"# {note}\nnewmtl scan\nKa 1.000 1.000 1.000\nKd 1.000 1.000 1.000\nKs 0.000 0.000 0.000\nd 1.0\nillum 1\nmap_Kd {texture}\n".encode("ascii")


def stl(V: np.ndarray, T: np.ndarray, note: str) -> bytes:
    X = V.astype(np.float32)[T]
    n = np.cross(X[:, 1] - X[:, 0], X[:, 2] - X[:, 0])
    n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-20)
    a = np.zeros(len(T), np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]))
    a["n"], a["v"] = n, X
    return note.encode("ascii")[:80].ljust(80) + np.uint32(len(T)).astype("<u4").tobytes() + a.tobytes()  # must not start with "solid"


def picture(img: np.ndarray) -> bytes:
    from PIL import Image

    b = io.BytesIO()
    Image.fromarray(img).save(b, "PNG", compress_level=6)
    return b.getvalue()


def zipped(files: dict) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for n, data in files.items():
            i = zipfile.ZipInfo(n, (2026, 1, 1, 0, 0, 0))
            i.compress_type, i.external_attr = zipfile.ZIP_STORED if n.endswith(".png") else zipfile.ZIP_DEFLATED, 0o644 << 16
            z.writestr(i, data)
    return b.getvalue()


def files(res: dict, max_bytes: int, stand_in: bool = False) -> dict:
    """Result of ``live.mesh.build`` -> {name: bytes}: ``model*`` = the surface, ``model_print*`` = the solid. Over ``max_bytes`` the least needed are left out (``left_out``)."""
    info, out = res["info"], {}
    fake = "MADE-UP SCENE of the stand-in model, NOT the filmed place"
    if stand_in:
        info["stand_in"] = fake
    for key, base in (("print", "model_print"), ("surface", "model")):
        if res[key] is None:
            continue
        V, T, C = res[key]
        i = info[key]
        size = f"scaled so that the longest edge is {info['size_mm']:g} mm: {i['mm_per_model_unit']:.6g} mm per model unit. The REAL size is not known"
        what = "closed solid for printing" if key == "print" else "open surface as measured, NOT printable as it is"
        notes = ["PATCHWORK-LIVE " + what, "unit = mm, z up (up is estimated)", size, "vertex colours: v x y z r g b", *([fake] if stand_in else [])]
        img, uv = atlas(T, C)
        three = {f"{base}.obj": obj(V, T, C, uv, f"{base}.mtl", notes), f"{base}.mtl": mtl(f"{base}_texture.png", notes[0]), f"{base}_texture.png": picture(img)}
        out[f"{base}_obj.zip"] = zipped(three)
        out[f"{base}.stl"] = stl(V, T, f"PATCHWORK-LIVE {'MADE-UP SCENE ' if stand_in else ''}{key} mm z-up, real size not known")
        if key == "surface":
            out.update(three)
        i["texture_px"] = int(img.shape[0])
    left = []
    room = max_bytes - 2 ** 16
    for group in (("model.obj", "model.mtl", "model_texture.png"), ("model.stl",), ("model_obj.zip",), ("model_print_obj.zip",)):  # first the copies of what is in a zip
        if sum(map(len, out.values())) > room:
            left += [n for n in group if out.pop(n, None) is not None]
    info["left_out"] = left
    info["files"] = {n: len(b) for n, b in out.items()}
    return {"mesh.json": json.dumps(info, ensure_ascii=False, indent=1, allow_nan=False).encode("utf-8"), **out}


def main(argv=None) -> int:
    from live import mesh

    d = Path((argv or sys.argv[1:])[0])
    job = json.loads((d / "job.json").read_text())
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT, MEMORY_LIMIT))
    except (ImportError, ValueError, OSError):
        pass
    try:
        with np.load(d / "in.npz") as z:
            data = {k: z[k] for k in z.files}
        got = files(mesh.build(data, job["mode"], job["size_mm"], job["wall_mm"], job["limit_s"]), job["max_bytes"], job["stand_in"])
    except mesh.MeshError as exc:
        (d / "failed.json").write_text(json.dumps({"why": str(exc)}))
        return 0
    except MemoryError:
        (d / "failed.json").write_text(json.dumps({"why": "not enough memory"}))
        return 0
    (d / "out").mkdir()
    for n, b in got.items():
        (d / "out" / n).write_bytes(b)
    return 0


if __name__ == "__main__":
    sys.exit(main())
