"""T2 (L-004): short splat refinement of a finished stream segment.

    python -m live.refine --run <live.run --t2 output folder> [--steps 300,1000] [--device cuda] [--backend auto|gsplat|stub]

T1 (``live.run``) puts points into the map within seconds. After the segment (here: the whole replayed stream) has ended, T2
starts from the live map's per-frame points and the live poses and runs the harness's X-REF ``lowop`` optimisation unchanged
(``recon.eval.methods.gsplat_train``: opacity 0.3 start, poses refined too, 300 or 1000 steps).

* Order: this module runs AFTER the stream, on the whole of it. L-005: ``live.run --t2-segments`` refines finished segments
  beside the stream (``live.schedule``, ``live.refiner``, ``live.segments``); this one stays as the comparison.
* Comparison: the *offline* path = the same frames in one feed-forward call (the batch call of ``live.run``), the same map
  filters and point budget, the same optimisation.
* Evaluation views: ``live.run --t2`` leaves the harness's held-out frames (``recon.eval.splits``) out of the stream. They are
  placed as in the harness (``ref_sim3``: reference pose through the Sim3 of the input frames). Input views are scored too.
* ``t2_latency_s`` = end of stream -> last live update done + handover (write + read of the initial points) + optimiser set-up +
  optimisation + export. Process start, imports, CUDA start-up and kernel compilation are listed apart (``prewarm_s``): a
  service would keep the refiner running, as the model worker is kept.
* ``--backend stub`` (CPU tests): NO optimisation; the initial points come back as they are and are drawn by the CPU renderer.
  Its numbers say nothing about quality or time.

Writes ``<run>/t2.json`` (after every row: a crash keeps the finished ones) and ``<run>/t2_compare.png``.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path
from typing import Optional

import numpy as np
from PIL import Image, ImageDraw, ImageFont

SCHEMA = "live-t2/0.1"
DURATION_S = 30  # the harness split whose held-out frames are used
SOURCES = ("live", "offline")
POINT_OPACITY = 0.95  # drawing the point map


def _split(sess):
    from recon.eval import splits

    return splits.make_split(sess.frame_ids, sess.t, sess.manual, DURATION_S)


def held_out_ids(sess) -> list[int]:
    return [int(f) for f in _split(sess).heldout_ids]


# --------------------------------------------------------------------------- hand-over (called by live.run)
def write_initial(d: Path, st, ids: Optional[list] = None) -> int:
    """Poses and per-frame points of ``ids`` (default: every frame of the map) as a method_out folder that X-REF ``lowop``
    can start from. Returns the number of points."""
    from recon.eval.gaussians import from_points
    from recon.eval.methods.base import MethodOutput

    if not st.kept:
        raise ValueError("no integrated per-frame points were kept")
    fp = {k: np.concatenate([w[k] for w in st.kept]) for k in ("points", "colors", "frame", "radius")}
    if ids is None:
        ids = sorted(st.glob_c2w)
    else:
        ids = sorted(ids)
        m = np.isin(fp["frame"], ids)
        fp = {k: v[m] for k, v in fp.items()}
    placeholder = from_points(np.zeros((1, 3)), np.zeros((1, 3)), np.ones(1))  # X-REF loads gaussians.ply but lowop does not use it
    MethodOutput(ids, np.stack([st.glob_c2w[f] for f in ids]), [st.intrinsics[f] for f in ids], placeholder,
                 {"note": "initial state of live.refine; gaussians.ply is a placeholder"}, frame_points=fp).save(d)
    return int(len(fp["points"]))


def link_images(d: Path, sess, ids: list) -> None:
    """The training images of ``ids`` (links), nothing else in the folder."""
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    for f in ids:
        (d / f"{f:06d}{sess.rgb[f].suffix.lower()}").symlink_to(sess.rgb[f].resolve())


def _write_source(d: Path, st) -> dict:
    """One source for the refinement after the stream, + the displayed point map."""
    t0 = time.perf_counter()
    n = write_initial(d, st)
    dt = time.perf_counter() - t0
    mp = st.settings.map
    ex = st.gmap.export(mp.conf_min, mp.min_views)
    np.savez(d / "map.npz", points=ex["points"], colors=ex["colors"], voxel=st.gmap.voxel)
    return {"write_s": dt, "n_points": n, "n_map_points": int(len(ex["points"])), "n_frames": len(st.glob_c2w)}


def write_t2_input(out: Path, live, batch, sess, telemetry: dict) -> dict:
    out = Path(out)
    if out.exists():
        shutil.rmtree(out)
    info = {"schema": SCHEMA, "session": str(Path(sess.path).resolve()), "held_out": held_out_ids(sess),
            "sources": {"live": _write_source(out / "live", live), "offline": _write_source(out / "offline", batch)}}
    info["sources"]["live"]["before_s"] = max(0.0, float(telemetry["lag_at_end_s"]))
    info["sources"]["live"]["before_is"] = "end of the stream -> last live map update done (virtual clock)"
    tm = batch.windows[-1]["timing_s"]
    info["sources"]["offline"]["before_s"] = float(tm.get("wall", 0.0))
    info["sources"]["offline"]["before_is"] = "one feed-forward call on all keyframes (without the map merge)"
    (out / "t2_input.json").write_text(json.dumps(info, indent=1), encoding="utf-8")
    return info


# --------------------------------------------------------------------------- refinement
class _Stub:
    """CPU stand-in: hands the initial points back. No optimisation."""

    name = "stub (no optimisation)"

    def __init__(self, init_dir: Path):
        self.init_dir = init_dir

    def load(self, device: str) -> None:
        pass

    def run(self, input_dir: Path, config: str, timer=None):
        from recon.eval.gaussians import from_points
        from recon.eval.methods.base import MethodOutput

        with timer.stage("preprocess"):
            mo = MethodOutput.load(self.init_dir)
            z = np.load(self.init_dir / "frame_points.npz")
            g = from_points(z["points"], z["colors"] / 255.0, z["radius"], opacity=POINT_OPACITY)
        return MethodOutput(mo.frame_ids, mo.c2w, mo.intrinsics, g, {"refine": {"stub": True, "n_gaussians_init": len(g)}})


def pick_backend(asked: str, device: str) -> str:
    from recon.eval.render import gsplat_available

    if asked != "auto":
        return asked
    if device == "cpu":
        return "stub"
    if not gsplat_available():  # never fall back to the stub on a GPU job: its numbers could be taken for real ones
        raise RuntimeError("gsplat / CUDA is not available in this python; --backend stub exists for CPU tests only")
    return "gsplat"


def _trainer(backend: str, init_dir: Path):
    if backend == "stub":
        return _Stub(init_dir)
    from recon.eval.methods.gsplat_train import GsplatTrainer

    return GsplatTrainer("X-REF", init_dir=init_dir)


def _gpu(tr, reset: bool = False) -> Optional[float]:
    t = getattr(tr, "torch", None)
    if t is None or not t.cuda.is_available():
        return None
    if reset:
        t.cuda.empty_cache()
        t.cuda.reset_peak_memory_stats()
        return None
    return t.cuda.max_memory_allocated() / 2 ** 30


# --------------------------------------------------------------------------- views and scores
class Views:
    """Evaluation views of one run: input keyframes (a subset) and the held-out frames, same images for every variant."""

    def __init__(self, sess, held: list, input_ids: list, n_input: int):
        from live.evaluate import min_spread_of, reference_poses
        from recon.eval import splits

        self.sess, self.split, self.inputs = sess, _split(sess), splits.subsample(sorted(input_ids), n_input)
        self.ref_name, self.ref = reference_poses(sess)
        self.held = [h for h in held if h in self.ref]
        self.min_spread = min_spread_of(sess, self.ref_name, self.ref, sorted(input_ids)) if self.ref else 0.0
        self._img: dict = {}

    def image(self, f: int):
        from recon.eval.heldout import load_eval_image

        if f not in self._img:
            self._img[f] = load_eval_image(self.sess.rgb[f])
        return self._img[f]

    def cameras(self, ids: list, c2w: np.ndarray, ks: list) -> tuple[dict, dict, str]:
        """{frame: (c2w, K)} of input and held-out views in this variant's world."""
        from recon.eval.heldout import mean_intrinsics
        from recon.eval.heldout_diag import ref_pose_in_model
        from recon.eval.run_all import placement_sim3

        pos, kk = dict(zip(ids, c2w)), dict(zip(ids, ks))
        inp = {f: (pos[f], kk[f]) for f in self.inputs}
        al, status, _ = placement_sim3(ids, c2w, self.ref, self.split, self.min_spread)
        held = {}
        if status == "OK":
            for h in self.held:
                near = sorted(ids, key=lambda f: abs(f - h))[:2]
                held[h] = (ref_pose_in_model(self.ref[h], al), mean_intrinsics([kk[f] for f in near]))
        return inp, held, status

    def render(self, draw, cams: dict) -> list:
        from recon.eval.gaussians import scale_intrinsics

        out = []
        for f, (T, k) in cams.items():
            gt, _, (sx, sy) = self.image(f)
            img, alpha = draw(T, scale_intrinsics(k, sx, sy), gt.shape[1], gt.shape[0])
            out.append((f, img, gt, alpha))
        return out


def score(pairs: list, device: str) -> Optional[dict]:
    from recon.eval.metrics.appearance import score_frames

    if not pairs:
        return None
    lp_err = None
    try:
        _, s = score_frames(pairs, use_lpips=device != "cpu", lpips_device=device)
    except Exception as exc:  # noqa: BLE001 - LPIPS fetches a backbone; without it the other scores still stand
        lp_err = f"{type(exc).__name__}: {exc}"
        _, s = score_frames(pairs, use_lpips=False)
    keys = ("psnr_db", "ssim", "lpips_alex", "hole_pct")
    return {**{k: s.get(k) for k in keys}, "n_frames": len(pairs), **({"lpips_error": lp_err} if lp_err else {})}


def _font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1
        return ImageFont.load_default()


def picture(path: Path, columns: list, frames: list, stub: bool) -> None:
    """columns = [(title, {frame: image float})]; one row per frame."""
    h, w = columns[0][1][frames[0]].shape[:2]
    if w < 420:  # small test images: room for the column titles
        h, w = round(h * 420 / w), 420
    top, gap = 30, 6
    W, H = len(columns) * (w + gap) - gap, top + len(frames) * (h + gap) - gap
    im = Image.new("RGB", (W, H), (255, 255, 255))
    dr = ImageDraw.Draw(im)
    for c, (title, imgs) in enumerate(columns):
        x = c * (w + gap)
        dr.text((x + 6, 6), title + (" [STUB]" if stub and c else ""), fill=(0, 0, 0), font=_font(16))
        for r, f in enumerate(frames):
            im.paste(Image.fromarray((np.clip(imgs[f], 0, 1) * 255).round().astype(np.uint8)).resize((w, h)), (x, top + r * (h + gap)))
    im.save(path)


# --------------------------------------------------------------------------- main
def refine_run(run: Path, steps: list, device: str = "cpu", backend: str = "auto", n_input_views: int = 12, n_pictures: int = 3) -> dict:
    from recon.eval.gaussians import from_points
    from recon.eval.methods.base import MethodOutput
    from recon.eval.methods.gsplat_train import refine_config
    from recon.eval.metrics.resources import StageTimer
    from recon.eval.render import make_renderer
    from recon.eval.session import load_session

    run = Path(run)
    inp = run / "t2_input"
    info = json.loads((inp / "t2_input.json").read_text(encoding="utf-8"))
    backend = pick_backend(backend, device)
    stub = backend == "stub"
    sess = load_session(Path(info["session"]))
    ids = MethodOutput.load(inp / "live").frame_ids
    off = MethodOutput.load(inp / "offline").frame_ids
    if set(ids) & set(info["held_out"]):
        raise RuntimeError("held-out frames are among the training frames")
    if set(ids) != set(off):  # L-005 (QA L-004 L1): the two paths must start from the same frames
        raise RuntimeError(f"live and offline hold different frames ({len(ids)} and {len(off)}): not comparable")
    views = Views(sess, info["held_out"], ids, n_input_views)
    train = inp / "train"
    link_images(train, sess, ids)
    doc = {"schema": SCHEMA, "backend": "stub (no optimisation)" if stub else "gsplat X-REF lowop", "stub": stub, "device": device,
           "session_id": sess.session_id, "n_train_frames": len(ids), "held_out": info["held_out"], "input_views_scored": views.inputs,
           "reference_poses": views.ref_name, "sources": info["sources"], "prewarm_s": None, "rows": [],
           "assumption": "the refinement runs after the segment has ended, not beside the stream (same GPU)",
           "latency_note": "t2_latency_s = before_s + handover_s + optimise_s; prewarm_s (CUDA start, kernel compilation) and process start are not in it",
           "heldout_placement": "ref_sim3 (reference pose through the Sim3 of the input frames)"}
    pics: dict = {}

    def save() -> None:
        (run / "t2.json").write_text(json.dumps(doc, indent=1, default=float), encoding="utf-8")

    def evaluate(name: str, g, c2w, ks) -> dict:
        draw, rname = make_renderer(g, "cpu" if stub else "gsplat")
        ci, ch, status = views.cameras(ids, np.asarray(c2w), ks)
        pi, ph = views.render(draw, ci), views.render(draw, ch)
        pics[name] = {f: img for f, img, _, _ in (ph or pi)}
        return {"renderer": rname, "placement": status, "input": score(pi, device), "heldout": score(ph, device)}

    for src in SOURCES:
        row = {"source": src, "steps": 0, "what": "point map"}
        try:
            z, mo = np.load(inp / src / "map.npz"), MethodOutput.load(inp / src)
            g = from_points(z["points"], z["colors"] / 255.0, np.full(len(z["points"]), 0.5 * float(z["voxel"])), opacity=POINT_OPACITY)
            row.update(n_gaussians=len(g), **evaluate(f"{src} points", g, mo.c2w, mo.intrinsics))
        except Exception as exc:  # noqa: BLE001 - one failed row must not lose the others
            row["error"] = f"{type(exc).__name__}: {exc}"
        doc["rows"].append(row)
        save()
    # every short run before the longer ones: if the time runs out, the 300-step comparison is there
    for n in steps:
        for src in SOURCES:
            row = {"source": src, "steps": int(n), "what": "refined"}
            tr = None
            try:
                tr = _trainer(backend, inp / src)
                t = time.perf_counter()
                tr.load(device)  # also sets the seed; compiles the kernels the first time
                if doc["prewarm_s"] is None:
                    doc["prewarm_s"] = time.perf_counter() - t
                _gpu(tr, reset=True)
                timer = StageTimer()
                t = time.perf_counter()
                mo = tr.run(train, config=refine_config("FF-LIVE", n, "lowop"), timer=timer)
                wall = time.perf_counter() - t
                s = info["sources"][src]
                row.update(before_s=s["before_s"], handover_s=s["write_s"], optimise_s=wall, stages_s=dict(timer.stages),
                           t2_latency_s=s["before_s"] + s["write_s"] + wall, gpu_mem_peak_gib=_gpu(tr), n_gaussians=len(mo.gaussians),
                           refine={k: v for k, v in (mo.extra.get("refine") or {}).items() if k != "params"})
                row.update(evaluate(f"{src} {n}", mo.gaussians, mo.c2w, mo.intrinsics))
            except Exception as exc:  # noqa: BLE001
                row["error"] = f"{type(exc).__name__}: {exc}"
            doc["rows"].append(row)
            save()
            h = row.get("heldout") or {}
            print(f"[t2] {src} {n} steps: " + (row.get("error") or f"latency {row['t2_latency_s']:.1f} s, {row['n_gaussians']} Gaussians, held-out PSNR "
                  f"{h.get('psnr_db')}"), flush=True)
    try:
        cols = [("Live points (T1)", "live points")] + [(f"T2 refined, {n} steps", f"live {n}") for n in steps]
        cols = [(t, pics[k]) for t, k in cols if k in pics]
        common = sorted(set.intersection(*[set(c[1]) for c in cols])) if cols else []
        if common:
            from recon.eval.splits import subsample

            use = subsample(common, n_pictures)
            picture(run / "t2_compare.png", [("Photo", {f: views.image(f)[0] for f in use})] + cols, use, stub)
            doc["picture"] = {"file": "t2_compare.png", "frames": use, "kind": "held-out" if set(use) <= set(views.held) else "input"}
    except Exception as exc:  # noqa: BLE001
        doc["picture"] = {"error": f"{type(exc).__name__}: {exc}"}
    save()
    return doc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m live.refine")
    ap.add_argument("--run", required=True, type=Path, help="output folder of live.run --t2")
    ap.add_argument("--steps", default="300", help="comma list, e.g. 300,1000")
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--backend", default="auto", choices=("auto", "gsplat", "stub"), help="auto = gsplat, or the stub with --device cpu")
    ap.add_argument("--input-views", type=int, default=12)
    ap.add_argument("--pictures", type=int, default=3)
    a = ap.parse_args(argv)
    d = refine_run(a.run, [int(x) for x in a.steps.split(",") if x], a.device, a.backend, a.input_views, a.pictures)
    bad = [r for r in d["rows"] if r.get("error")] + ([d["picture"]] if (d.get("picture") or {}).get("error") else [])
    print(f"[t2] {len(d['rows'])} rows, {len(bad)} failed -> {a.run / 't2.json'}")
    for b in bad:
        print(f"[t2] failed: {b.get('source', 'picture')} {b.get('steps', '')}: {b['error']}")
    return 3 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
