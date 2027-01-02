"""L-012, GPU check on a public scene: the live poses, the calculation after the session, and what the mesh gets out of it. Numbers and rendered pictures only.

    python3 -m live.final_check --session <folder> --method FF-MA --runner resident --device cuda --out <folder> [--calls 60,100] [--quality standard]

Writes ``final_check.json`` and PNGs (renders of the mesh, points from above and from the side, cuts). The material file (it holds photos) and the meshes stay under ``_work`` and are deleted at the end;
``tools/open_data/hf_upload`` takes neither of them along anyway.

* **poses** against the session's reference (DL3DV's own COLMAP poses: a reference, not a measurement): live, the calls as they came, after ``settle``; for every number of frames per call in ``--calls``
* **walls** (``spread``): on the large planes of each version's own points, the distances of the points from the plane within 12 % of the median depth: width between the 10th and the 90th percentile,
  and the share farther than 2 % away (a second copy of the wall). In % of the median depth, so the scale does not matter. Lower is better; it is no proof that the wall is where it should be
* **photo**: the textured mesh seen from cameras of the session against the photos taken there: PSNR where the mesh is, and how much of the picture it covers. The photos made the texture, so this is a check, not a test on new views"""

from __future__ import annotations

import argparse
import io
import json
import shutil
import sys
import time
from pathlib import Path

import numpy as np

from live import clean as cl
from live import final, glb, material, mesh, remake, shot
from live.controls import from_preset
from live.evaluate import min_spread_of, reference_poses, session_path_length, trajectory_metrics
from live.pipeline import run_live
from live.run import _clean, run_digest
from live.source import ReplaySource
from live.window import WindowCaller
from recon.eval.session import load_session

SCHEMA = "live-final-check/0.1"


def spread(d: dict, n_pts: int = 200_000, band: float = 0.12, tol: float = 0.02) -> dict:
    """Thickness of the large planes in the points of a set. % of the median depth."""
    T = cl.cv_poses(d["c2w"])
    s = max(1, int((d["z"].shape[1] * d["z"].shape[2] / 12_000) ** 0.5))
    X, N = [], []
    for z, c, M in zip(d["z"], d["cam"], T):
        z = z[::s, ::s]
        z = np.where(cl.edges(z, 0.12, 0.25), 0, z)
        n = final._normals(z, c / s)
        k = (z > 0) & np.isfinite(n).all(-1)
        X.append(cl.world(z, c / s, M, k)), N.append(n[k] @ M[:3, :3].T)
    X, N = np.concatenate(X), np.concatenate(N)
    k = np.random.default_rng(0).permutation(len(X))[:n_pts]
    X, N = X[k], N[k]
    z0 = float(np.median(d["z"][d["z"] > 0][::101]))
    left, rng, rows = np.ones(len(X), bool), np.random.default_rng(1), []
    for _ in range(10):
        idx = np.flatnonzero(left)
        if len(idx) < 0.03 * len(X):
            break
        sub, best = rng.choice(idx, min(len(idx), 40_000), replace=False), None
        for i in rng.choice(idx, 150):
            m = (np.abs((X[sub] - X[i]) @ N[i]) < tol * z0) & (N[sub] @ N[i] > 0.95)
            if best is None or m.sum() > best[0]:
                best = m.sum(), i
        n, o = N[best[1]], float(X[best[1]] @ N[best[1]])
        for _ in range(4):  # the densest layer
            k = idx[(np.abs(X[idx] @ n - o) < tol * z0) & (N[idx] @ n > 0.9)]
            if len(k) < 50:
                break
            c = X[k].mean(0)
            v = np.linalg.svd(X[k] - c, full_matrices=False)[2][2]
            n = v * np.sign(v @ n)
            o = float(c @ n)
        e = X[idx] @ n - o
        k = (np.abs(e) < band * z0) & (N[idx] @ n > 0.85)
        if k.sum() < 0.02 * len(X):
            left[idx[k]] = False
            continue
        e = 100 * e[k] / z0
        rows.append([float(k.sum() / len(X)), float(np.ptp(np.percentile(e, [10, 90]))), float((np.abs(e) > 100 * tol).mean())])
        left[idx[k]] = False
    if not rows:
        return {"planes": 0}
    r = np.array(rows)
    w = r[:, 0] / r[:, 0].sum()
    return {"planes": len(r), "share_of_points": round(float(r[:, 0].sum()), 3), "width_pct": round(float(w @ r[:, 1]), 3), "second_layer": round(float(w @ r[:, 2]), 4), "rows": [[round(float(x), 4) for x in y] for y in r]}


def photo_fit(g: dict, cams: np.ndarray, ids, photos: list, K: np.ndarray, which) -> dict:
    """``g``: glb.read; ``cams``: of ``live.remake.build``. PSNR of the rendered mesh against the photos at these cameras."""
    from PIL import Image

    im = np.asarray(Image.open(io.BytesIO(g["image"])).convert("RGB"))
    V = g["V"]
    uv = np.stack([g["uv"][:, 0], 1 - g["uv"][:, 1]], 1)[g["T"]].reshape(-1, 2)
    rows = []
    for j in which:
        T = cams[j]
        W, H = photos[j].size
        X = (V - T[:3, 3]) @ T[:3, :3]
        z = np.where(X[:, 2] > 1e-3, X[:, 2], np.nan)
        tri, bary, _ = shot.raster(np.stack([K[j][0] * X[:, 0] / z + K[j][2], K[j][1] * X[:, 1] / z + K[j][3], z], 1), g["T"], W, H)
        got, k = shot.shade(V, g["T"], tri, bary, None, uv, im, light=False).astype(float), tri >= 0
        e = ((got - np.asarray(photos[j], float)) ** 2)[k].mean() if k.any() else np.nan
        rows.append([int(ids[j]), round(float(10 * np.log10(255 ** 2 / max(e, 1e-9))), 2), round(float(k.mean()), 3)])
    return {"columns": ["frame_id", "psnr_db", "covered"], "rows": rows, "psnr_db_median": float(np.nanmedian([r[1] for r in rows])), "covered_median": float(np.median([r[2] for r in rows]))}


def pictures(name: str, files: dict, info: dict, d: dict, out: Path) -> None:
    from PIL import Image

    g = glb.read(files["model.glb"])
    im = np.asarray(Image.open(io.BytesIO(g["image"])).convert("RGB"))
    uv = np.stack([g["uv"][:, 0], 1 - g["uv"][:, 1]], 1)[g["T"]].reshape(-1, 2)
    V, T = g["V"], g["T"]
    how = dict(uv=uv, image=im, light=False)
    save = lambda n, a: Image.fromarray(a).save(out / f"{name}_{n}.png")  # noqa: E731
    top = V[:, 2].max()
    save("top", shot.ortho(V, T, 2, 1000, above=0.8 * top, **how))
    save("top_shape", shot.ortho(V, T, 2, 1000, above=0.8 * top))
    save("side", shot.ortho(V, T, 1, 1000, **how))
    lo, hi = V.min(0), V.max(0)
    save("cut_level", shot.draw_cut(shot.cut(V, T, 2, 0.45 * top), 1000, box=(lo[:2], hi[:2])))
    save("cut_upright", shot.draw_cut(shot.cut(V, T, 1, 0.5 * (lo[1] + hi[1])), 1000, box=(lo[[0, 2]], hi[[0, 2]])))
    M = np.array(info["glb"]["map_to_glb"])
    n = len(d["ids"])
    for k, j in enumerate((n // 6, n // 2, 5 * n // 6)):  # from where somebody stood, a step aside
        c = d["c2w"][j]
        eye, to = c[:3, 3] + 0.03 * np.linalg.norm(hi - lo) / np.linalg.norm(M[0, :3]) * c[:3, 0], c[:3, 3] - c[:3, 2]
        z = lambda p: (M[:3, :3] @ p + M[:3, 3]) @ glb.ZUP_TO_YUP  # noqa: E731
        save(f"view{k + 1}", shot.view(V, T, z(eye), z(to), 1000, 680, 0.75, **how))
        save(f"view{k + 1}_shape", shot.view(V, T, z(eye), z(to), 1000, 680, 0.75))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m live.final_check")
    ap.add_argument("--session", type=Path, required=True), ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--method", default="FF-MA"), ap.add_argument("--runner", default="resident"), ap.add_argument("--device", default="cuda"), ap.add_argument("--weights"), ap.add_argument("--truth", type=Path)
    ap.add_argument("--calls", default="60,100", help="frames per call to compare, joined with commas; the mesh is made with the first")
    ap.add_argument("--quality", default="standard", choices=remake.QUALITIES), ap.add_argument("--texture", type=int, default=4096, choices=remake.TEXTURES)
    ap.add_argument("--warm-start", type=int, default=3), ap.add_argument("--call-timeout", type=float, default=300.0), ap.add_argument("--load-timeout", type=float, default=600.0)
    ap.add_argument("--max-frames", type=int)
    a = ap.parse_args(argv)
    sizes = [int(x) for x in a.calls.split(",")]
    out, work = a.out, a.out / "_work"
    out.mkdir(parents=True, exist_ok=True)
    t0, sess = time.time(), load_session(a.session)
    name, ref = reference_poses(sess)
    s = from_preset("preview", warm_start=a.warm_start)
    c = WindowCaller(a.method, work, truth=a.truth, runner=a.runner, device=a.device, frame_points_max=s.window.frame_points_max, timeout_s=a.call_timeout, weights=a.weights, load_timeout_s=a.load_timeout,
                     input_long_side=s.window.input_long_side, frame_grid_max=mesh.GRID_PER_FRAME)
    res: dict = {"schema": SCHEMA, "session": sess.dir.name if hasattr(sess, "dir") else a.session.name, "method": a.method, "reference": name, "status": "RUNNING", "final": []}
    path = session_path_length(sess, ref) if ref else None

    def poses(glob):
        m = trajectory_metrics(glob, ref, min_spread_of(sess, name, ref, sorted(glob)), path) if ref else None
        return None if m is None else {k: m[k] for k in ("ate_pct", "are_deg", "n", "path_length", "sim3_scale") if k in m}

    def note():
        (out / "final_check.json").write_text(json.dumps(_clean(res), indent=1, ensure_ascii=False), encoding="utf-8")

    say = lambda x: print(f"[final] {time.time() - t0:6.1f}s {x}", flush=True)  # noqa: E731
    try:
        c.open(warmup_size=sess.image_size())
        c.warm(s.window, sess.image_size())
        t = time.perf_counter()
        st = run_live(ReplaySource(sess, max_frames=a.max_frames), s, c, keep_depth=True)
        live = final.live_only(st)
        res["live"] = {"seconds": time.perf_counter() - t, "keyframes": len(st.keyframes), "in_map": len(st.glob_c2w), "digest": run_digest(st), "poses": poses(st.glob_c2w), "harmony": final.harmony(live)["score"], "walls": spread(live), "walls_cleaned": spread(cl.clean(live)[0])}
        say(f"live: {res['live']['in_map']} keyframes, poses {res['live']['poses']}, harmony {res['live']['harmony']:.3f}, walls {res['live']['walls'].get('width_pct')} -> cleaned {res['live']['walls_cleaned'].get('width_pct')}")
        note()
        best = None
        gpu = []
        c_call = c.call

        def call(frames, index):  # the memory of every large call
            r = c_call(frames, index)
            gpu.append({"frames": len(frames), "status": r.status, "timing_s": {k: r.timing.get(k) for k in ("wall", "infer", "infer_forward", "infer_mask", "preprocess", "postprocess")}, "gpu_mem_peak_gib": r.info.get("gpu_mem_peak_gib")})
            return r

        c.call = call
        for n in sizes:
            gpu.clear()
            try:
                depth, c2w, ci = final.calls(st, c, n)
                raw = final.stack(depth, c2w)
                r = {"per_call": n, "calls": ci, "gpu": list(gpu), "poses_calls": poses(c2w), "walls_calls": spread(raw)}
                t = time.perf_counter()
                d, info = final.run(st, _Again(depth, c2w, ci), n)
                r.update(info=info, settle_s=time.perf_counter() - t, poses=poses({int(f): T for f, T in zip(d["ids"], d["c2w"])}), walls=spread(d), walls_cleaned=spread(cl.clean(d)[0]))
                best = best or (d, info)
                say(f"final {n} per call: calls {r['poses_calls']} -> {r['poses']}, used {info['used']}, harmony {info['harmony']}, walls {r['walls_calls']['width_pct'] if r['walls_calls']['planes'] else None} -> "
                    f"{r['walls'].get('width_pct')} -> cleaned {r['walls_cleaned'].get('width_pct')}, steady {info['steady']}, unit {info['metres_per_unit']}")
            except final.FinalError as exc:
                r = {"per_call": n, "error": str(exc), "gpu": list(gpu)}
                say(f"final {n} per call: {exc}")
            res["final"].append(r)
            note()
        c.close()
        image, res["mesh"] = {p.frame_id: p.image for p in st.keyframes}, {}
        for what, d, info in (("live", live, None), *([("final", *best)] if best else [])):
            t = time.perf_counter()
            b, mi = material.write(d, image, st.intrinsics, info)
            (work / f"{what}.pwm").write_bytes(b)
            t1 = time.perf_counter()
            try:
                m = material.read(b)
                r = remake.build(m, {"quality": a.quality, "texture": a.texture, "print": what == "final"}, tell=lambda s_, x: None)
            except mesh.MeshError as exc:
                res["mesh"][what] = {"error": str(exc), "material": mi}
                continue
            i = r["info"]
            n = len(m["photos"])
            res["mesh"][what] = {"material": mi, "material_s": t1 - t, "seconds": r["seconds"], "files": i["files"], **{k: i[k] for k in ("surface", "print", "real_size", "texture", "clean", "flat_planes")}}
            if i["texture"]:
                res["mesh"][what]["photo"] = photo_fit(glb.read(r["files"]["model.glb"]), r["cameras"], m["set"]["ids"], m["photos"], m["K"], np.unique(np.linspace(0, n - 1, 8).round().astype(int)))
                pictures(what, r["files"], i, m["set"], out)
            say(f"mesh {what}: {i['surface']['triangles']} triangles, seconds {sum(r['seconds'].values()):.0f}, material {mi['bytes'] / 1e6:.1f} MB, photo {(res['mesh'][what].get('photo') or {}).get('psnr_db_median')} dB, size {i['real_size']['box_m']} m (estimated)")
            note()
        res["status"] = "OK" if best and "error" not in res["mesh"].get("final", {"error": 1}) else "PARTIAL"
        res["seconds"] = time.time() - t0
        note()
    finally:
        c.close()
        for p in (*work.glob("*.pwm"), work / "_stage", work / "_calls"):
            shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink(missing_ok=True)
    say(f"done: {res['status']}")
    return 0 if res["status"] == "OK" else 4


class _Again:
    """The calls that were just made, handed to ``final.run`` without asking the model again."""

    def __init__(self, depth, c2w, info):
        self.got = depth, c2w, info


if __name__ == "__main__":
    sys.exit(main())
