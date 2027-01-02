"""L-012: material + options -> mesh files. A function of its two arguments: no server, no model, no graphics card, the same bytes every time.

    python3 -m live.remake material.pwm --out <folder> [--quality draft|standard|fine] [--clean off|light|medium|strong] [--texture 0|1024|2048|4096|8192] [--no-flat] [--print] [--size-mm 100] [--wall-cm 10] [--metres-per-unit 1.0]
    python3 -m live.remake --job <folder>        what the server starts: <folder>/material.pwm + job.json -> out/, failed_<part>.json, progress.json on the way

Options (also ``options`` of ``POST /api/remake``), all with a default:

====================  ==========================  ======================================================================================
``quality``           ``standard``                ``draft`` (60 000 triangles), ``standard`` (300 000), ``fine`` (800 000)
``clean``             ``medium``                  ``live.clean``: off, light, medium, strong
``texture``           4096                        edge of the atlas; 0 = one colour per vertex
``flat``              true                        large walls and floors made flat
``print``             false                       also a closed solid
``size_mm``           100                         longest edge of the files in mm
``wall_cm``           10                          thickness of the printed walls in the REAL place. Needs ``metres_per_unit``; without it 2 mm as before
``metres_per_unit``   null                        null = the model's estimate out of the material; a number = measured (a door, a tape)
``poses``             ``final``                   ``live`` = the poses of the live run
``ceiling``           ``keep``                    stage 3: ``remove``
``cut_height_m``      null                        stage 3: everything above goes
``regions``           []                          stage 4: volumes whose points do not count
====================  ==========================  ======================================================================================

The last three are refused with a value other than the default until they exist: a mesh that ignores a wish would look as if it had been granted."""

from __future__ import annotations

import io
import json
import os
import sys
import time
from pathlib import Path
from typing import Optional

import numpy as np
from scipy.spatial import cKDTree

from live import clean as cl
from live import dense, glb, material, mesh, mesh_files, texture
from live.mesh import Clock, MeshError

SCHEMA = "live-mesh/0.2"
DEFAULTS = {"quality": "standard", "clean": "medium", "texture": 4096, "flat": True, "print": False, "size_mm": mesh.SIZE_MM, "wall_cm": 10.0, "metres_per_unit": None, "poses": "final",
            "ceiling": "keep", "cut_height_m": None, "regions": []}
QUALITIES = ("draft", "standard", "fine")
TEXTURES = (0, *texture.SIZES)
LATER = {"ceiling": "keep", "cut_height_m": None, "regions": []}
JPEG_QUALITY = 88
MAX_BYTES = 120 * 2 ** 20
dense.QUALITY["draft"] = {"res": 200, "triangles": 60_000, "piece": 0.01, "voxels": 12_000_000}
STEPS = {"read": 0.02, "clean": 0.13, "fuse": 0.40, "simplify": 0.65, "photos": 0.78, "texture": 0.88, "print": 0.95, "write": 1.0}  # end of each step, as a share of the whole


class OptionsError(ValueError):
    def __init__(self, field: str, message: str, allowed=()):
        super().__init__(message)
        self.field, self.allowed = field, list(allowed)


def options(o: Optional[dict]) -> dict:
    """The options with the defaults filled in, or ``OptionsError`` (never the refused value in the text)."""
    o = {} if o is None else o
    if not isinstance(o, dict) or any(k not in DEFAULTS for k in o):
        raise OptionsError("options", "options: an object with known names", DEFAULTS)
    out = {**DEFAULTS, **o}

    def one_of(k, allowed):
        if isinstance(out[k], (list, dict)) or out[k] not in allowed or type(out[k]) is not type(allowed[0]):
            raise OptionsError(k, f"options.{k}: not a known value", allowed)

    def number(k, lo, hi, none=False):
        v = out[k]
        if none and v is None:
            return
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            raise OptionsError(k, f"options.{k}: a number within the limits", (lo, hi))
        out[k] = float(v)

    for k, v in LATER.items():
        if out[k] != v:
            raise OptionsError(k, f"options.{k}: not built yet", (v,))
    one_of("quality", QUALITIES), one_of("clean", cl.LEVELS), one_of("texture", TEXTURES), one_of("flat", (True, False)), one_of("print", (True, False)), one_of("poses", ("final", "live"))
    number("size_mm", *mesh.SIZE_RANGE), number("wall_cm", 1, 100), number("metres_per_unit", 1e-3, 1e3, True)
    return out


def _turn(c2w: np.ndarray, R: np.ndarray) -> np.ndarray:
    T = c2w.copy()
    T[:, :3, :3], T[:, :3, 3] = R @ T[:, :3, :3], T[:, :3, 3] @ R.T
    return T


def build(m: dict, o: Optional[dict] = None, limit_s: float = 0.0, max_bytes: int = MAX_BYTES, tell=lambda step, x: None, stand_in: Optional[bool] = None) -> dict:
    """``m``: from ``material.read`` -> {name: bytes}, ``mesh.json`` first. ``tell(step, share of the whole)``. ``MeshError``: no surface, no time."""
    from PIL import Image

    o = options(o)
    stand_in = bool(m["manifest"].get("stand_in")) if stand_in is None else stand_in
    clock = Clock(limit_s)
    names = list(STEPS)

    def say(step, x=1.0):
        i = names.index(step)
        a = STEPS[names[i - 1]] if i else 0.0
        tell(step, a + (STEPS[step] - a) * x)

    d = dict(m["set"])
    if o["poses"] == "live":
        d["c2w"] = d["c2w_live"]
    metres = o["metres_per_unit"] or (d.get("metres_per_unit") if o["poses"] == "final" else None)
    d, cleaned = cl.clean(d, o["clean"], lambda x: say("clean", x))
    clock.lap("clean")
    up, how = mesh.up_vector(d["c2w"])
    R = mesh.to_z(up)
    d["c2w"] = _turn(d["c2w"], R)
    V, T, info = dense.surface(d, clock, o["quality"], o["flat"], lambda s, x: say(s, x))
    N, A = dense.face_normals(V, T)
    z, turn = mesh.snap_up(np.array([0.0, 0, 1]), N, A)
    if turn is not None:
        Q = mesh.to_z(z)
        V, R = V @ Q.T, Q @ R
        d["c2w"] = _turn(d["c2w"], Q)
        how += " + horizontal planes"
    Q = mesh.straight(V)
    V, R = V @ Q.T, Q @ R
    d["c2w"] = _turn(d["c2w"], Q)
    tol = max(info["trunc"], 0.01 * float(np.median(d["z"][d["z"] > 0][::101])))
    img = uv = cams = None
    if o["texture"]:
        try:
            b = texture.bake(V, T, d, m["photos"], m["K"], o["texture"], tol, clock, lambda s, x: say(s, x))
            img, uv, C, tex = b["image"], b["uv"], b["colors"], b["info"]
            cams = b["poses"]
        except ValueError as exc:
            raise MeshError(str(exc)) from None
        say("texture")
    else:
        C, tex = _vertex_colours(V, T, d, m, tol, clock), None
    lo, hi = V.min(0), V.max(0)
    L = float((hi - lo).max())
    mm = o["size_mm"] / L
    out = {"schema": SCHEMA, "options": o, "unit": "mm", "size_mm": o["size_mm"],
           "note": "STL and OBJ are scaled so that the longest edge of the box is size_mm. GLB is in metres" + (" (estimated)." if metres else ": the real size is not known, its unit is the model's own."),
           "real_size": {"metres_per_unit": metres, "from": "given" if o["metres_per_unit"] else "the model's estimate, not measured" if metres else "not known",
                         "box_m": [round(float(x) * metres, 3) for x in hi - lo] if metres else None, "file_scale": f"1:{1000 * L * metres / o['size_mm']:.1f}" if metres else None},
           "up": {"axis": "+z", "estimated": True, "from": how, "turned_to_planes_deg": turn, "warning": "estimated, not measured"},
           "colours": "the photos themselves, cut to the surface: treat it like a photo" if img is not None else "one colour per vertex, taken from the photos",
           "clean": cleaned, "texture": tex, "flat_planes": info["flat_planes"], "surface": {}, "print": None}

    def place(X, s):
        t = -np.array([*(X.min(0) + X.max(0))[:2] / 2, X[:, 2].min()]) * s
        M = np.eye(4)
        M[:3, :3], M[:3, 3] = s * R, t
        return X * s + t, {"mm_per_model_unit": s, "map_to_file": [[float(x) for x in r] for r in M]}

    Vs, where = place(V, mm)
    out["surface"] = {"status": "OK", "what": "the surface as it was measured: open, for looking at. NOT printable as it is", **mesh.check(Vs, T), **where, "voxel_mm": info["voxel"] * mm,
                      **{k: info[k] for k in ("removed_pieces", "n_depth_values", "n_frames", "raw_triangles", "grid")}}
    clock.lap("check")
    fake = ["MADE-UP SCENE of the stand-in model, NOT the filmed place"] if stand_in else []
    if fake:
        out["stand_in"] = fake[0]
    files: dict = {}
    jpg = None
    if img is not None:
        q = io.BytesIO()
        Image.fromarray(img).save(q, "JPEG", quality=JPEG_QUALITY, subsampling=0)
        jpg = q.getvalue()
        tex["bytes"] = len(jpg)
    g, gw = place(V, metres or 1.0)
    if cams is not None:
        cams = cams.copy()
        cams[:, :3, 3] = cams[:, :3, 3] * (metres or 1.0) + np.array(gw["map_to_file"])[:3, 3]
    M = np.eye(4)
    M[:3, :3] = glb.ZUP_TO_YUP
    out["glb"] = {"unit": "metres, estimated" if metres and not o["metres_per_unit"] else "metres" if metres else "model units (real size not known)", "map_to_glb": [[float(x) for x in r] for r in M @ np.array(gw["map_to_file"])],
                  "up": "+y (glTF)", "textured": jpg is not None}
    files["model.glb"] = glb.write(g, T, uv, jpg, C if jpg is None else None, {"unit": out["glb"]["unit"], **({"stand_in": fake[0]} if fake else {})})
    notes = ["PATCHWORK-LIVE open surface as measured, NOT printable as it is", "unit = mm, z up (up is estimated)", f"longest edge {o['size_mm']:g} mm: {mm:.6g} mm per model unit",
             f"real size estimated: {out['real_size']['file_scale']}" if metres else "the REAL size is not known", *fake]
    if jpg is not None:
        i, t, F = glb.weld(T, uv)
        files["model_obj.zip"] = mesh_files.zipped({"model.obj": _obj(Vs, T, t, F, "model.mtl", notes), "model.mtl": mesh_files.mtl("model_texture.jpg", notes[0]), "model_texture.jpg": jpg})
    else:
        files["model_obj.zip"] = mesh_files.zipped({"model.obj": _obj(Vs, T, None, None, None, notes, C)})
    clock.lap("files")
    if o["print"]:
        say("print", 0.1)
        out["print"], more = _solid(V, T, C, info["voxel"], o, metres, place, clock, notes, stand_in)
        files.update(more)
        clock.lap("print")
    left = []
    for n in ("model_print_obj.zip", "model_obj.zip"):
        if sum(map(len, files.values())) > max_bytes - 2 ** 16 and n in files:
            files.pop(n)
            left.append(n)
    out.update(left_out=left, files={n: len(b) for n, b in files.items()})
    say("write")
    times = clock.parts  # not in the files: the same input gives the same bytes
    return {"files": {"mesh.json": json.dumps(out, ensure_ascii=False, indent=1, allow_nan=False, default=float).encode(), **files}, "info": out, "seconds": times, "cameras": cams}  # cameras: of the photos as the texture used them (CV), in the GLB's place and size but z up


def point_map(m: dict, level: str = "medium", voxel: Optional[float] = None, most: int = 400_000) -> tuple:
    """The point map of a material after cleaning, in the live map's world -> (PLY bytes with the columns of map.ply, info)."""
    from live import final
    from live.net.result import ply

    d, info = cl.clean(m["set"], level)
    rgb = np.stack([photo_colours(m["photos"][i], m["K"][i], d["cam"][i], d["z"].shape[1:]) for i in range(len(d["ids"]))])
    ex = final.points(d, voxel=voxel, rgb=rgb, most=most)
    fake = "MADE-UP SCENE, NOT the filmed place; " if m["manifest"].get("stand_in") else ""
    metres = d.get("metres_per_unit")
    note = f"PATCHWORK-LIVE after the session; {fake}unit = world of the live map" + (f", {metres:.5g} metres per unit (estimated)" if metres else ", NOT metres")
    return ply(ex["points"], ex["colors"], {"confidence": ex["conf"].astype(np.float32), "views": ex["n_views"].astype(np.int32)}, note), {"points": len(ex["points"]), "clean": info}


def _vertex_colours(V, T, d, m, tol, clock) -> np.ndarray:
    rgb = np.stack([photo_colours(m["photos"][i], m["K"][i], d["cam"][i], d["z"].shape[1:]) for i in range(len(d["ids"]))])
    return mesh.colour(V, mesh.normals(V, T), {"z": d["z"], "rgb": rgb, "cam": d["cam"], "c2w_cv": cl.cv_poses(d["c2w"])}, 2 * tol, clock)


def photo_colours(im, k, cam, hw) -> np.ndarray:
    """One colour per raster cell of a depth map. ``k``: fx, fy, cx, cy of the photo in pixels."""
    from PIL import Image

    h, w = hw
    W, H = im.size
    s = min(1.0, 1.5 * max(h, w) / max(W, H))
    pic = np.asarray(im.convert("RGB").resize((max(1, round(W * s)), max(1, round(H * s))), Image.BOX))
    x, y = (np.arange(w) - cam[2]) / cam[0] * k[0] + k[2], (np.arange(h) - cam[3]) / cam[1] * k[1] + k[3]
    return pic[np.clip((y / H * pic.shape[0]).astype(int), 0, pic.shape[0] - 1)][:, np.clip((x / W * pic.shape[1]).astype(int), 0, pic.shape[1] - 1)]


def _obj(V, T, t, F, mtl, notes, C=None) -> bytes:
    head = "".join(f"# {c}\n" for c in notes) + (f"mtllib {mtl}\n" if mtl else "")
    n = len(T)
    if C is not None:
        vs = ("v %.4f %.4f %.4f %.3f %.3f %.3f\n" * len(V)) % tuple(np.concatenate([V, C / 255.0], 1).ravel().tolist())
        return (head + vs + "o scan\n" + ("f %d %d %d\n" * n) % tuple((T + 1).ravel().tolist())).encode("ascii")
    vs = ("v %.4f %.4f %.4f\n" * len(V)) % tuple(V.ravel().tolist())
    vt = ("vt %.6f %.6f\n" * len(t)) % tuple(t.ravel().tolist())
    fs = ("f %d/%d %d/%d %d/%d\n" * n) % tuple(np.stack([T + 1, F + 1], -1).reshape(n, 6).ravel().tolist())
    return (head + vs + vt + "o scan\nusemtl scan\n" + fs).encode("ascii")


def _solid(V, T, C, voxel, o, metres, place, clock, notes, stand_in) -> tuple:
    """The closed solid of ``live.mesh.printable`` with the wall as it would be in the real place."""
    size, L = o["size_mm"], float(np.ptp(V, axis=0).max())
    wall = o["wall_cm"] / 100.0 / metres * size / L if metres else mesh.WALL_MM
    asked = {"wall_cm_asked": o["wall_cm"] if metres else None, "wall_mm_asked": round(wall, 3)}
    try:
        X, F, pi = mesh.printable(V, T, max(voxel, L / 260), max(size - wall, 0.5 * size) / L, wall, clock)
    except MeshError as exc:
        return {"status": "FAILED", "why": str(exc), **asked}, {}
    s = size / float(np.ptp(X, axis=0).max())
    Xs, where = place(X, s)
    c = mesh.check(Xs, F)
    got = pi["wall"] * s
    what = {"what": "closed solid: wall on both sides of the surface, small holes closed, base plate", **c, **where, "voxel_mm": pi["voxel"] * s, "wall_mm": got, **asked,
            "wall_cm": round(100 * pi["wall"] * metres, 2) if metres else None, "base_plate": True, **{k: pi[k] for k in ("holes_closed", "rims_left_open", "dropped_volume_frac", "filled_hollow_frac")},
            "not_checked": "self-intersections, overhangs, minimum detail of the printer"}
    if got > 1.15 * wall:
        what["wall_note"] = "thicker than asked for: this way of making the solid cannot go below about 1.7 % of the longest edge"
    if not c["watertight"] or not c["volume_mm3"] or c["volume_mm3"] <= 0:
        return {"status": "FAILED", "why": "the solid is not a closed manifold", **what}, {}
    dist, i = cKDTree(V).query(X)
    col = C[i]
    col[dist > pi["wall"]] = mesh.PLATE_GREY
    img, uv = mesh_files.atlas(F, col)
    note = "PATCHWORK-LIVE closed solid for printing"
    files = {"model_print_obj.zip": mesh_files.zipped({"model_print.obj": mesh_files.obj(Xs, F, col, uv, "model_print.mtl", [note, *notes[1:]]), "model_print.mtl": mesh_files.mtl("model_print_texture.png", note),
                                                       "model_print_texture.png": mesh_files.picture(img)}),
             "model_print.stl": mesh_files.stl(Xs, F, f"PATCHWORK-LIVE {'MADE-UP SCENE ' if stand_in else ''}print mm z-up")}
    return {"status": "OK", **what}, files


def _job(d: Path) -> int:
    job = json.loads((d / "job.json").read_text())
    last = [0.0]

    def tell(step, x):
        now = time.monotonic()
        if now - last[0] > 0.2 or x >= 1:
            last[0] = now
            (d / "progress.tmp").write_text(json.dumps({"step": step, "done": round(float(x), 3)}))
            os.replace(d / "progress.tmp", d / "progress.json")

    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (mesh_files.MEMORY_LIMIT,) * 2)
    except (ImportError, ValueError, OSError):
        pass
    (d / "out").mkdir()
    seconds: dict = {}

    def part(name, f):
        t = time.monotonic()
        why = None
        try:
            for n, b in f().items():
                (d / "out" / n).write_bytes(b)
        except (MeshError, material.MaterialError, OptionsError, FinalError) as exc:
            why = str(exc)
        except MemoryError:
            why = "not enough memory"
        seconds[name] = round(time.monotonic() - t, 2)
        if why:
            (d / f"failed_{name}.json").write_text(json.dumps({"why": why}))

    from live.final import FinalError

    got: dict = {}

    def load():
        got["m"] = material.read(d / material.NAME)
        return {}

    part("material", load)
    if got:
        if job.get("points"):
            part("points", lambda: {"map_final.ply": point_map(got["m"], job["options"]["clean"], job.get("voxel"))[0]})
        if job.get("mesh", True):
            part("mesh", lambda: build(got["m"], job["options"], job["limit_s"], job["max_bytes"], tell)["files"])
    (d / "seconds.json").write_text(json.dumps(seconds))
    return 0


def main(argv=None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="python3 -m live.remake", description="a mesh out of a material file, with other settings")
    ap.add_argument("material", type=Path, nargs="?")
    ap.add_argument("--job", type=Path, help=argparse.SUPPRESS)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--quality", choices=QUALITIES), ap.add_argument("--clean", choices=cl.LEVELS), ap.add_argument("--texture", type=int, choices=TEXTURES)
    ap.add_argument("--no-flat", action="store_true"), ap.add_argument("--print", action="store_true"), ap.add_argument("--size-mm", type=float), ap.add_argument("--wall-cm", type=float)
    ap.add_argument("--metres-per-unit", type=float), ap.add_argument("--poses", choices=("final", "live"))
    ap.add_argument("--limit-s", type=float, default=0.0)
    a = ap.parse_args(argv)
    if a.job:
        return _job(a.job)
    if a.material is None or a.out is None:
        ap.error("a material file and --out are needed")
    o = {k: getattr(a, k) for k in ("quality", "clean", "texture", "size_mm", "wall_cm", "metres_per_unit", "poses") if getattr(a, k) is not None}
    o.update({"flat": False} if a.no_flat else {}, **({"print": True} if a.print else {}))
    seen = [None]

    def tell(step, x):
        if step != seen[0]:
            seen[0] = step
            print(f"{100 * x:3.0f} % {step}", file=sys.stderr, flush=True)

    try:
        r = build(material.read(a.material), o, a.limit_s, tell=tell)
    except (MeshError, material.MaterialError, OptionsError) as exc:
        print(f"no mesh: {exc}", file=sys.stderr)
        return 1
    a.out.mkdir(parents=True, exist_ok=True)
    for n, b in r["files"].items():
        (a.out / n).write_bytes(b)
        print(f"{len(b):>12,}  {n}")
    print("seconds:", {k: round(v, 1) for k, v in r["seconds"].items()})
    return 0


if __name__ == "__main__":
    sys.exit(main())
