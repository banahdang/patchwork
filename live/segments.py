"""T2 beside the stream (L-005): hand-over of the segments, and, after the stream, their quality.

While the stream runs only ``write`` (points, poses, image links of one segment) is on the clock. Everything else here runs after
the stream: scores, the offline path, pictures of the timeline page, export.

* **Views**: input keyframes of the segment, and the harness's held-out frames, which the stream never saw. A held-out frame
  belongs to the segment whose keyframes surround it. Placement as in L-004 (``ref_sim3``: reference pose through one Sim3 of
  ALL input frames of the run, each with the pose its own segment ended up with): drift between segments costs quality here.
  ``heldout_own_sim3`` uses the Sim3 of the segment's own frames instead: what the segment is worth by itself.
* **Offline path**: the one-call batch, cut into the same frames, same steps.
* **Whole** (``whole``): every frame drawn with its own segment, scores averaged over the frames.
* **Seams** (``seams``): neighbouring segments are optimised independently and share only the live poses at the start. On the
  frames both were trained on, both are drawn from the same live pose: PSNR between the two pictures, next to each one's PSNR
  against the photo. A PSNR between them well above the PSNR against the photo = the seam is small next to the remaining error.
"""

from __future__ import annotations

import base64
import io
import json
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Optional

import numpy as np

from live.refine import POINT_OPACITY, Views, held_out_ids, link_images, score, write_initial
from live.schedule import SegmentScheduler, SegmentSettings, job_of

SCHEMA = "live-t2-segments/0.1"
SOURCES = ("live", "offline")
PICTURE_W = 360


class SegmentRunner:
    """Everything one ``live.run --t2-segments`` needs beside the pipeline."""

    def __init__(self, root: Path, sess, cfg: SegmentSettings, worker, device: str, modelled: bool):
        self.root, self.sess, self.cfg, self.worker, self.device, self.modelled = Path(root), sess, cfg, worker, device, modelled
        shutil.rmtree(self.root, ignore_errors=True)

    def scheduler(self, st) -> SegmentScheduler:
        return SegmentScheduler(self.cfg, st.telemetry, self.worker, lambda seg: self.write("live", seg, st), job_of(self.root, self.cfg), self.modelled,
                                on_closed=lambda seg: self.save_map("live", seg, st))

    def dir(self, source: str, seg) -> Path:
        return self.root / source / f"seg{seg.index}"

    def write(self, source: str, seg, st) -> None:
        d = self.dir(source, seg)
        write_initial(d / "init", st, seg.ids)
        link_images(d / "train", self.sess, seg.ids)

    def save_map(self, source: str, seg, st) -> None:
        """The point map a viewer sees at this moment (evaluation and page only)."""
        mp = st.settings.map
        ex = st.gmap.export(mp.conf_min, mp.min_views)
        np.savez(self.dir(source, seg) / "map.npz", points=ex["points"], colors=ex["colors"], voxel=st.gmap.voxel)

    def offline(self, sched: SegmentScheduler, batch) -> dict:
        """The same segments from the one-call batch, not on the clock. Returns {segment index: error or None}."""
        out = {}
        job = job_of(self.root, replace(self.cfg, chunk=0), "offline")
        for seg in sched.segments:
            try:
                self.write("offline", seg, batch)
                self.save_map("offline", seg, batch)
                self.worker.begin(job(seg))
                r = self.worker.step()
                while not r["done"]:
                    r = self.worker.step()
                out[seg.index] = None if r.get("ok") else str(r.get("error"))
            except Exception as exc:  # noqa: BLE001 - the live result stands without its comparison
                out[seg.index] = f"{type(exc).__name__}: {exc}"
        return out


def _load(d: Path) -> tuple:
    from recon.eval.gaussians import read_ply

    z = np.load(d / "cameras.npz")
    ks = [dict(zip(("fx", "fy", "cx", "cy"), map(float, k))) for k in z["K"]]
    g = read_ply(d / "gaussians.ply") if (d / "gaussians.ply").is_file() else None
    return [int(f) for f in z["frame_ids"]], np.asarray(z["c2w"], float), ks, g


def _map_gaussians(d: Path):
    from recon.eval.gaussians import from_points

    z = np.load(d / "map.npz")
    return from_points(z["points"], z["colors"] / 255.0, np.full(len(z["points"]), 0.5 * float(z["voxel"])), opacity=POINT_OPACITY)


def held_out_of(segments: list, held: list) -> dict:
    """{segment index: held-out frames}: the first segment that ends after the frame, else the last one."""
    out: dict = {s.index: [] for s in segments}
    for h in held:
        s = next((s for s in segments if s.new_ids[-1] > h), segments[-1])
        out[s.index].append(int(h))
    return out


def _jpeg(img: np.ndarray, w: int = PICTURE_W, quality: int = 72) -> str:
    from PIL import Image

    im = Image.fromarray((np.clip(img, 0, 1) * 255).round().astype(np.uint8))
    if im.width > w:
        im = im.resize((w, round(im.height * w / im.width)), Image.LANCZOS)
    b = io.BytesIO()
    im.save(b, "JPEG", quality=quality)
    return base64.b64encode(b.getvalue()).decode("ascii")


def _pool(rows: list) -> Optional[dict]:
    """Mean over the frames of several rows."""
    rows = [r for r in rows if r]
    n = sum(r["n_frames"] for r in rows)
    if not n:
        return None
    keys = ("psnr_db", "ssim", "lpips_alex", "hole_pct")
    return {**{k: (None if any(r.get(k) is None for r in rows) else sum(r[k] * r["n_frames"] for r in rows) / n) for k in keys}, "n_frames": n}


def evaluate(runner: SegmentRunner, st, batch, stream_end: float, n_input_views: int = 5, offline: bool = True) -> tuple[dict, list]:
    """Scores, seams and page pictures of a finished run -> (document for t2_segments.json, page views)."""
    from recon.eval.gaussians import scale_intrinsics
    from recon.eval.heldout import mean_intrinsics
    from recon.eval.heldout_diag import ref_pose_in_model
    from recon.eval.metrics.appearance import psnr
    from recon.eval.render import make_renderer
    from recon.eval.run_all import placement_sim3

    sched, sess = st.scheduler, runner.sess
    doc = {"schema": SCHEMA, **sched.report(stream_end), "stub": runner.modelled, "device": runner.device, "session_id": sess.session_id,
           "backend": "stub (no optimisation)" if runner.modelled else "gsplat X-REF lowop", "worker": {"starts": runner.worker.starts, "ready": runner.worker.ready}}
    segs = sched.segments
    held = held_out_ids(sess)
    doc["held_out"] = held
    if not segs:
        return {**doc, "rows": [], "whole": [], "seams": []}, []
    sources = ["live"]
    if offline and batch is not None and batch.gmap is not None:
        errs = runner.offline(sched, batch)
        doc["offline_errors"] = {k: v for k, v in errs.items() if v}
        sources.append("offline")
    all_ids = sorted(f for s in segs for f in s.new_ids)
    base = Views(sess, held, all_ids, len(all_ids))
    h_of = held_out_of(segs, base.held)
    doc["reference_poses"], doc["heldout_of_segment"] = base.ref_name, h_of
    draw_kind = "cpu" if runner.modelled else "gsplat"
    rows, seams, pics = [], [], {}
    for src in sources:
        state = st if src == "live" else batch
        for what in ("points", "refined"):
            # poses of the variant: the state's own, or what each frame's own segment made of them
            pos, kk, own, gs, err = {}, {}, {}, {}, {}
            for s in segs:
                d = runner.dir(src, s)
                try:
                    if what == "points":
                        p, k, g = {f: state.glob_c2w[f] for f in s.ids}, {f: state.intrinsics[f] for f in s.ids}, _map_gaussians(d)
                    else:
                        ids, c2w, ks, g = _load(d / "out")
                        p, k = dict(zip(ids, c2w)), dict(zip(ids, ks))
                    own[s.index], gs[s.index] = p, g
                    kk[s.index] = k
                    pos.update({f: p[f] for f in s.new_ids})
                except Exception as exc:  # noqa: BLE001 - one segment that failed must not lose the others
                    err[s.index] = f"{type(exc).__name__}: {exc}"
            ids = sorted(pos)
            al, place, _ = placement_sim3(ids, np.stack([pos[f] for f in ids]), base.ref, base.split, base.min_spread) if ids else (None, "NO_FRAMES", None)
            draws = {}
            for s in segs:
                row = {"source": src, "segment": s.index, "what": what, "steps": 0 if what == "points" else runner.cfg.steps}
                rows.append(row)
                if s.index in err:
                    row["error"] = err[s.index]
                    continue
                try:
                    draw, row["renderer"] = make_renderer(gs[s.index], draw_kind)
                    draws[s.index] = draw
                    row["n_gaussians"] = len(gs[s.index])
                    p, k = own[s.index], kk[s.index]
                    v = Views(sess, h_of[s.index], s.new_ids, n_input_views)
                    v._img = base._img
                    near_k = lambda h: mean_intrinsics([k[f] for f in sorted(p, key=lambda f: abs(f - h))[:2]])  # noqa: E731, B023
                    row["input"] = score(v.render(draw, {f: (p[f], k[f]) for f in v.inputs}), runner.device)
                    row["placement"] = place
                    if place == "OK":
                        row["heldout"] = score(v.render(draw, {h: (ref_pose_in_model(base.ref[h], al), near_k(h)) for h in v.held}), runner.device)
                    ph = sorted(p)
                    al2, place2, _ = placement_sim3(ph, np.stack([p[f] for f in ph]), base.ref, base.split, base.min_spread)
                    row["placement_own"] = place2
                    if place2 == "OK":
                        row["heldout_own_sim3"] = score(v.render(draw, {h: (ref_pose_in_model(base.ref[h], al2), near_k(h)) for h in v.held}), runner.device)
                    if src == "live":  # page pictures: the same fixed camera (live pose) for both versions
                        mid = s.new_ids[len(s.new_ids) // 2]
                        cams = {mid: (st.glob_c2w[mid], st.intrinsics[mid], "keyframe")}
                        if what == "points" and place == "OK" and v.held:
                            h = v.held[len(v.held) // 2]
                            pics[("cam", s.index)] = (h, ref_pose_in_model(base.ref[h], al), near_k(h))
                        if ("cam", s.index) in pics:
                            h, T, kh = pics[("cam", s.index)]
                            cams[h] = (T, kh, "heldout")
                        for f, (T, kf, kind) in cams.items():
                            gt, _, (sx, sy) = v.image(f)
                            img, _ = draw(T, scale_intrinsics(kf, sx, sy), gt.shape[1], gt.shape[0])
                            pics.setdefault(("pic", s.index, f), {"kind": kind, "photo": _jpeg(gt)})[what] = _jpeg(img)
                except Exception as exc:  # noqa: BLE001
                    row["error"] = f"{type(exc).__name__}: {exc}"
            if what == "refined":
                for a, b in zip(segs, segs[1:]):
                    if a.index not in draws or b.index not in draws or not b.overlap_ids:
                        continue
                    q = []
                    for f in b.overlap_ids:
                        gt, _, (sx, sy) = base.image(f)
                        k = scale_intrinsics(state.intrinsics[f], sx, sy)
                        A, B = (draws[x.index](state.glob_c2w[f], k, gt.shape[1], gt.shape[0])[0] for x in (a, b))
                        q.append((psnr(A, B), psnr(A, gt), psnr(B, gt)))
                    m = np.mean(q, 0)
                    seams.append({"source": src, "segments": [a.index, b.index], "frames": b.overlap_ids, "psnr_between_db": float(m[0]),
                                  "psnr_first_vs_photo_db": float(m[1]), "psnr_second_vs_photo_db": float(m[2])})
            del draws, gs
    whole = []
    for src in sources:
        for what in ("points", "refined"):
            r = [x for x in rows if x["source"] == src and x["what"] == what]
            whole.append({"source": src, "what": what, "n_segments": len(r), "n_failed": sum("error" in x for x in r),
                          **{k: _pool([x.get(k) for x in r]) for k in ("input", "heldout", "heldout_own_sim3")}})
    doc.update(rows=rows, whole=whole, seams=seams,
               heldout_placement="ref_sim3 over all input frames of the run (heldout) / of the segment (heldout_own_sim3)",
               points_note="points = the live map as it was when the segment closed (offline: the whole batch map)")
    return doc, page_views(st, segs, pics)


def page_views(st, segs: list, pics: dict) -> list:
    """Fixed viewpoints of the timeline page with the times at which they change (virtual clock from the stream start)."""
    t0 = st.telemetry.stream_t0 or 0.0
    since = {}
    for w in st.windows:
        for f in w.get("new_frames", []):
            since[f] = w["telemetry"]["ready_v"]
    out = []
    for s in segs:
        for (tag, *key) in sorted((k for k in pics if k[0] == "pic" and k[1] == s.index), key=lambda k: pics[k]["kind"] != "keyframe"):
            f, p = key[1], pics[(tag, *key)]
            if "points" not in p:
                continue
            # a held-out view is worth showing once the keyframes on both sides of it are in the map
            t_pts = since.get(f) or max([since[g] for g in sorted(since, key=lambda g: abs(g - f))[:2]], default=0.0)
            out.append({"segment": s.index, "frame": int(f), "kind": p["kind"], "t_points": round(t_pts, 3), "t_closed": round(s.closed - t0, 3),
                        "t_refined": None if s.ready is None or "refined" not in p else round(s.ready - t0, 3),
                        "photo": p["photo"], "points": p["points"], "refined": p.get("refined")})
    return out


def export_gaussians(runner: SegmentRunner, st, out: Path) -> dict:
    """Refined segments as .ply (+ .spz) for the web viewer (three.js + Spark), y up. The folder name starts with ``_stage_``:
    ``tools.open_data.hf_upload`` never uploads such folders."""
    from live.timeline_page import display_frame
    from recon.eval.gaussians import save_spz, write_ply

    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    ids = sorted(st.glob_c2w)
    R, c, _ = display_frame(np.stack([st.glob_c2w[f] for f in ids]))
    Ry = np.stack([R[0], R[2], -R[1]])  # display x, y, z-up -> x, y-up, z towards the viewer
    info = {"frame": "x_viewer = R (x_live - centre); y up, right-handed; scale = the live map's own unit (NOT metres)", "R": Ry.tolist(), "centre": c.tolist(), "segments": []}
    for s in st.scheduler.segments:
        if s.ready is None:
            continue
        g = _load(runner.dir("live", s) / "out")[3].transformed(1.0, Ry, -Ry @ c)
        ply = write_ply(out / f"segment_{s.index:02d}.ply", g)
        rec = {"index": s.index, "frames": s.new_ids, "overlap": s.overlap_ids, "n_gaussians": len(g), "ply": ply.name}
        try:
            rec["spz"] = {"file": f"segment_{s.index:02d}.spz", **save_spz(out / f"segment_{s.index:02d}.spz", g)}
        except Exception as exc:  # noqa: BLE001 - the .ply is enough
            rec["spz"] = {"error": f"{type(exc).__name__}: {exc}"}
        info["segments"].append(rec)
    (out / "segments.json").write_text(json.dumps(info, indent=1), encoding="utf-8")
    return info
