"""CLI: replay a recorded session as a live stream and grow a map.

    python -m live.run --session <session folder> --method SYN-PTS --truth <truth.npz> \
        --window 8 --stride 4 --preset preview --out <folder> [--drop 0.1] [--realtime] [--seed 0]

Writes ``<out>/live_run.json`` (schema ``live-run/0.2-draft``), ``<out>/timeline.html`` and
``<out>/map_final.npz`` (exported map points, colours, confidence).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Optional

import numpy as np

from live import SCHEMA, breakdown, options
from live.controls import DEFAULT_PRESET, PRESET_ALIASES, PRESETS, from_preset, settings as make_settings
from live.diagnose import diagnose
from live.evaluate import compare, map_agreement, min_spread_of, reference_poses, run_batch, session_path_length, timing_metrics, trajectory_metrics
from live.map import ALIGN_MODES
from live.pipeline import LiveState, run_live
from live.preview import quality
from live.publish import Publisher
from live.refine import held_out_ids, write_t2_input
from live.refiner import STUB_MODEL, RefineWorker
from live.schedule import SegmentSettings
from live.segments import SegmentRunner, evaluate as evaluate_segments, export_gaussians as write_gaussians
from live.source import ReplaySource
from live.window import REPO, WindowCaller, accel_report, accel_text
from recon.eval.session import load_session


def _clean(o):
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, np.ndarray):
        return _clean(o.tolist())
    if isinstance(o, (np.floating,)):
        return float(o)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, float) and not np.isfinite(o):
        return None
    if isinstance(o, Path):
        return str(o)
    return o


CALL_PATHS = {"worker": "staging folder -> python -m recon.eval.worker (new process per call) -> method_out",
              "resident": "staging folder -> python -m live.resident (one process, model loaded once, JSON lines) -> method_out",
              "inproc": "staging folder -> wrapper loaded once in this process -> method output"}


def _resident_summary(caller: WindowCaller, st: LiveState) -> dict:
    """Load / warm-up / first and later inference times of the resident worker, kept apart."""
    ok = [w for w in st.windows if w.get("status") == "OK"]
    inf = [w["timing_s"].get("infer", 0.0) for w in ok]
    gm = [((w.get("worker") or {}).get("gpu_mem_peak_gib") or {}) for w in st.windows]
    peak = [g.get(k) for g in gm for k in ("torch", "nvml") if isinstance(g.get(k), (int, float))]
    return {**caller.startup, "restarts": caller.restarts,
            "first_call_infer_s": inf[0] if inf else None,
            "later_infer_median_s": float(np.median(inf[1:])) if len(inf) > 1 else None,
            "later_infer_max_s": float(np.max(inf[1:])) if len(inf) > 1 else None,
            "gpu_mem_peak_gib": max(peak) if peak else None,
            "log": "_work/resident_worker.log",
            "note": "spawn/import/load (+warm-up on grey frames of the camera size) happen BEFORE the stream and are not in the "
                    "virtual-clock latency; a restart during the stream puts its load on that call"}


def run_digest(st: LiveState) -> str:
    """Deterministic content of a run: keyframes, global poses (1e-6), map (see GlobalMap.digest)."""
    h = hashlib.sha256()
    h.update(json.dumps([int(p.frame_id) for p in st.keyframes]).encode())
    for f in sorted(st.glob_c2w):
        h.update(np.round(st.glob_c2w[f], 6).tobytes())
    h.update((st.gmap.digest() if st.gmap is not None else "-").encode())
    return h.hexdigest()


def run(session: Path, method: str, out: Path, preset: str = DEFAULT_PRESET, sensitivity: Optional[float] = None,
        degree: Optional[float] = None, window: Optional[int] = None, stride: Optional[int] = None, truth: Optional[Path] = None,
        drop: float = 0.0, spike_prob: float = 0.0, spike_s: float = 0.0, seed: int = 0, realtime: bool = False,
        runner: str = "worker", device: str = "cpu", batch: bool = True, page: bool = True, max_frames: Optional[int] = None,
        overflow: str = "coarsen", max_points: Optional[int] = None, keep_outputs: bool = False, align: str = "centres+depth",
        warm_start: int = 0, late_policy: str = "wait", late_frame_s: float = 1.0, prewarm: bool = True, weights: Optional[str] = None,
        call_timeout_s: float = 900.0, load_timeout_s: float = 1800.0, label: Optional[str] = None,
        input_long_side: Optional[int] = None, diag: bool = False, caller: Optional[WindowCaller] = None,
        batch_state: Optional[LiveState] = None, t2: bool = False, anchors: int = 0, segments: Optional[SegmentSettings] = None,
        t2_backend: str = "auto", t2_model: str = STUB_MODEL, t1_model_s: Optional[float] = None, export_gaussians: bool = False,
        accel: Optional[str] = None, preview: int = 0, preview_anchors: int = 2, preview_every: int = 1, kf_interval_s: float = 0.0,
        send_max_points: int = 40_000, send_format: str = "full", preview_first: int = 0, start_fast: bool = False) -> dict:
    """``segments`` (L-005): refine finished segments beside the stream (``live.schedule``); holds the same frames out as ``t2``.
    ``t2_model`` / ``t1_model_s``: modelled seconds for the CPU stub / for a full window call (examples and tests).
    ``t2`` (L-004): the harness's held-out frames never enter the stream, and the inputs of the refinement after the stream
    (``live.refine``) are written to ``<out>/t2_input``.
    ``caller``: an already open caller to reuse (``live.grid``: one model load for many settings); it stays open.
    ``batch_state``: a batch result of the same keyframes and resolution to compare with instead of a new batch call."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    extra = dict(overflow=overflow, max_points=max_points, align=align, warm_start=warm_start, late_policy=late_policy, late_frame_s=late_frame_s,
                 input_long_side=input_long_side, anchors=anchors, accel=accel, preview=preview, preview_anchors=preview_anchors,
                 preview_every=preview_every, kf_interval_s=kf_interval_s, preview_first=preview_first, start_fast=start_fast)
    if preset in PRESETS or preset in PRESET_ALIASES:
        cfg = from_preset(preset, sensitivity=sensitivity, degree=degree, window=window, stride=stride, **extra)
    else:
        cfg = make_settings(0.5 if sensitivity is None else sensitivity, 0.5 if degree is None else degree, "custom", window, stride, **extra)
    if t2 and not batch:
        raise ValueError("t2 needs the batch call (the offline path it is compared with)")
    sess = load_session(Path(session))
    src = ReplaySource(sess, hold_out=held_out_ids(sess) if t2 or segments else (), drop=drop, spike_prob=spike_prob, spike_s=spike_s, seed=seed, realtime=realtime, max_frames=max_frames)
    if export_gaussians and not segments:
        raise ValueError("export_gaussians needs segments")
    grid_max = GRID_POINTS_PER_FRAME if (diag or align == "points") else 0
    own = caller is None
    if own:
        caller = WindowCaller(method, out / "_work", truth=truth, runner=runner, device=device, frame_points_max=cfg.window.frame_points_max,
                              keep_outputs=keep_outputs, timeout_s=call_timeout_s, weights=weights, load_timeout_s=load_timeout_s,
                              input_long_side=cfg.window.input_long_side, frame_grid_max=grid_max)
    else:
        caller.frame_points_max, caller.input_long_side, caller.frame_grid_max = cfg.window.frame_points_max, cfg.window.input_long_side, grid_max
        runner, device = caller.runner, caller.device
    seg = None
    try:
        if segments:
            seg = _segment_runner(out, sess, segments, device, t2_backend, t2_model, load_timeout_s)
        return _run(out, method, src, cfg, caller, runner, device, batch, page, truth, prewarm, label,
                    dict(window=window, stride=stride, preset=preset, drop=drop, spike_prob=spike_prob, spike_s=spike_s, seed=seed,
                         realtime=realtime, truth=Path(truth).name if truth else None, max_frames=max_frames, warm_start=warm_start,
                         late_policy=late_policy, runner=runner, prewarm=prewarm, label=label, align=align, diag=diag,
                         input_long_side=input_long_side, t2=t2, anchors=anchors, segments=segments and asdict(segments), t2_backend=t2_backend,
                         t2_model=t2_model if seg and seg.modelled else None, t1_model_s=t1_model_s, accel=cfg.window.accel, preview=preview,
                         kf_interval_s=kf_interval_s, send_max_points=send_max_points, send_format=send_format), diag, batch_state, own, t2, seg, t1_model_s,
                    export_gaussians, keep_outputs)
    finally:
        if seg:
            seg.worker.stop()
            if not keep_outputs:
                shutil.rmtree(seg.root, ignore_errors=True)
        if own:
            caller.close()


def _segment_runner(out: Path, sess, cfg: SegmentSettings, device: str, backend: str, model: str, load_timeout_s: float) -> SegmentRunner:
    """The resident T2 worker, started and warmed up before the stream."""
    from recon.eval.run_all import python_for_env

    env = dict(os.environ, PYTHONPATH=str(REPO) + os.pathsep + os.environ.get("PYTHONPATH", ""), PYTHONUNBUFFERED="1")
    w = RefineWorker(device, python_for_env("ff"), env, out / "_work" / "refine_worker.log", backend, model, load_timeout_s)
    w.start()
    return SegmentRunner(out / "_work" / "t2seg", sess, cfg, w, device, w.ready.get("backend") == "stub")


GRID_POINTS_PER_FRAME = 1200  # L-003: pixel-lattice points per frame (align mode "points", --diag)


def _run(out: Path, method: str, src: ReplaySource, cfg, caller: WindowCaller, runner: str, device: str, batch: bool, page: bool,
         truth: Optional[Path], prewarm: bool, label: Optional[str], args: dict, diag: bool = False,
         batch_state: Optional[LiveState] = None, own_caller: bool = True, t2: bool = False,
         seg: Optional[SegmentRunner] = None, t1_model_s: Optional[float] = None, export: bool = False, keep_outputs: bool = False) -> dict:
    if runner == "resident" and own_caller:
        caller.open(warmup_size=src.session.image_size() if prewarm else None)
    if prewarm:
        caller.warm(cfg.window, src.session.image_size())
    st = run_live(src, cfg, caller, keep_points=t2 or seg is not None, scheduler=seg.scheduler if seg else None, t1_model_s=t1_model_s,
                  publisher=Publisher(args.get("send_max_points", 40_000), args.get("send_format", "full")))
    caller.accel = ""  # everything after the stream is evaluation: always the plain model
    tel = st.telemetry.summary(st.stream_end)
    res = {
        "schema": SCHEMA,
        "session": src.describe(),
        "label": label,
        "method": {"code": method, "kind": caller.spec.kind, "runner": runner, "device": device, "call_path": CALL_PATHS[runner]},
        "resident": _resident_summary(caller, st) if runner == "resident" else None,
        "late": st.late,
        "settings": cfg.as_dict(),
        "keyframes": {**st.keyframe_summary, "ids": [int(p.frame_id) for p in st.keyframes]},
        "windows": st.windows,
        "map": None if st.gmap is None else {"n_points": len(st.gmap), "voxel": st.gmap.voxel, "scene_scale": st.scene_scale,
                                             "voxel_rule": "voxel_frac x median camera-point distance of the first window",
                                             "coverage_cell": st.cell, "max_points": st.gmap.max_points, "overflow": st.gmap.overflow,
                                             "cap_events": [e.__dict__ for e in st.gmap.events],
                                             "n_exported": int(len(st.gmap.export(cfg.map.conf_min, cfg.map.min_views)["points"]))},
        "telemetry": tel,
        "server_breakdown": breakdown.of_run(st),
        "previews": st.previews,
        "accel": accel_report(cfg.window.accel, st.windows, caller.accel_off),
        "failures": st.failures,
        "determinism": {"digest": run_digest(st), "covers": "keyframe ids, global poses (1e-6), map voxels / points / colours / views / confidence"},
        "environment": {"python": platform.python_version(), "platform": platform.platform(), "numpy": np.__version__},
        "args": args,
    }
    sess = src.session
    if cfg.window.preview:
        ref_name, ref = reference_poses(sess)
        res["preview_quality"] = quality(st, ref, lambda poses, r: trajectory_metrics(poses, r, min_spread_of(sess, ref_name, r, sorted(poses)), session_path_length(sess, r)))
    dur = float(np.ptp(np.asarray(sess.t, float))) if len(sess.t) > 1 else 0.0
    input_fps = (len(sess.t) - 1) / dur if dur > 0 else None
    res["metrics"] = {"timing": timing_metrics(st, tel, input_fps), "trajectory": None, "map_agreement": None,
                      "limits": "DL3DV / phone sessions have no geometric ground truth: trajectory = keyframe poses vs the session's "
                                "reference poses (DL3DV-provided / SfM), map = agreement with the one-call batch map, not accuracy"}
    b = None
    if batch and st.gmap is not None:
        b = batch_state if batch_state is not None else run_batch(st, caller)
        res["offline_comparison"] = compare(st, b, src.session, truth)
        res["realtime_loss"] = res["offline_comparison"]["loss"]
        res["metrics"]["trajectory"] = {"reference_poses": res["offline_comparison"]["reference_poses"],
                                        **res["offline_comparison"]["trajectory"]}
        mp = cfg.map
        res["metrics"]["map_agreement"] = map_agreement(st, b, mp.conf_min, mp.min_views)
        bt = res["offline_comparison"].get("batch_timing_s") or {}
        res["metrics"]["timing"]["batch_infer_s"] = bt.get("infer")
    if diag and st.gmap is not None:
        try:
            res["diagnosis"] = diagnose(st, b if b is not None and b.gmap is not None else None, sess, caller if batch else None)
        except Exception as exc:  # noqa: BLE001 - an evaluation-only extra must not lose the run
            res["diagnosis"] = {"error": f"{type(exc).__name__}: {exc}"}
        (out / "window_poses.json").write_text(json.dumps(_clean(window_poses(st, sess))), encoding="utf-8")
    if st.gmap is not None:
        ex = st.gmap.export()
        np.savez_compressed(out / "map_final.npz", points=ex["points"].astype(np.float32), colors=ex["colors"], conf=ex["conf"].astype(np.float32),
                            n_views=ex["n_views"])
    if t2 and st.gmap is not None and b is not None and b.gmap is not None:
        res["t2_input"] = write_t2_input(out / "t2_input", st, b, sess, tel)
    views = []
    if seg is not None:
        res["t2_segments"] = st.scheduler.report(st.stream_end)
        try:
            doc, views = evaluate_segments(seg, st, b, st.stream_end)
        except Exception as exc:  # noqa: BLE001 - the scores come after the stream; the run and its timing stand without them
            doc = {**res["t2_segments"], "stub": seg.modelled, "error": f"{type(exc).__name__}: {exc}"}
            res["t2_segments"]["evaluation_error"] = doc["error"]
        if doc.get("whole"):
            res["t2_segments"].update(whole=doc["whole"], seams=doc["seams"])
        res["t2_segments"]["load"]["keep_up"] = doc.setdefault("load", {})["keep_up"] = _t2_keep_up(res)
        res["t2_segments"].update(stub=seg.modelled, gpu_memory=_gpu_memory(res, doc))
        doc["gpu_memory"] = res["t2_segments"]["gpu_memory"]
        (out / "t2_segments.json").write_text(json.dumps(_clean(doc), indent=1), encoding="utf-8")
        if export:
            res["t2_segments"]["export"] = {"folder": "_stage_gaussians", **write_gaussians(seg, st, out / "_stage_gaussians")}
    if t1_model_s is not None:
        res["telemetry"]["clock_note"] = f"MODELLED: a full window call = {t1_model_s} s on the virtual clock (not measured)"
    res = _clean(res)
    (out / "live_run.json").write_text(json.dumps(res, indent=1, ensure_ascii=False), encoding="utf-8")
    if page and st.snapshots:
        from live.timeline_page import build_page

        build_page(res, st, out / "timeline.html", views=views)
    return {"result": res, "state": st, "out": out, "batch": b}


def _t2_keep_up(res: dict) -> dict:
    """How long a segment must be so that its refinement fits into the idle time of an endless stream like this one."""
    tm, w = res["metrics"]["timing"], [s["work_s"] for s in res["t2_segments"]["segments"] if s["work_s"] > 0]
    rho, dt = tm.get("budget_ratio"), tm.get("keyframe_interval_median_s")
    comp, need = tm.get("compute_per_update_median_s"), tm.get("time_budget_per_update_s")
    work = float(np.median(w)) if w else None
    if res["args"].get("t1_model_s") is not None and res["telemetry"].get("n_updates"):
        comp = res["args"]["t1_model_s"]
        rho = comp / need if need else None
    idle = None if rho is None else 1.0 - rho
    s = work / idle if work and idle and idle > 0 else None
    return {"t1_load": rho, "work_per_segment_median_s": work, "seconds_needed_per_segment": s, "keyframes_needed_per_segment": s / dt if s and dt else None,
            "note": "work per segment / idle share of the lane; shorter segments pile up in a long stream (the rest is worked off when it ends)"}


def _gpu_memory(res: dict, doc: dict) -> dict:
    t2 = [s.get("gpu_mem_peak_gib") for s in doc.get("segments", []) if s.get("gpu_mem_peak_gib") is not None]
    t1 = res["metrics"]["timing"]["gpu_mem_peak_gib"]
    return {"t1_worker_peak_gib": t1, "t2_worker_peak_gib": max(t2) if t2 else None, "sum_gib": t1 + max(t2) if t2 and t1 else None,
            "note": "two processes on one card; T2 = its own tensors (torch), each process adds a CUDA context of a few hundred MiB"}


def window_poses(st: LiveState, sess) -> dict:
    """Raw window poses + the applied Sim3 + reference poses: enough to redo any pose analysis without a GPU."""
    ref_name, ref = reference_poses(sess)
    r = lambda a: np.round(np.asarray(a, float), 7)  # noqa: E731
    return {"schema": "live-window-poses/0.1", "convention": "patchwork-gl-c2w-v1", "reference_poses": ref_name,
            "reference": {int(f): r(T) for f, T in ref.items()},
            "windows": [{"ids": w["ids"], "new": w["new"], "c2w": [r(w["c2w"][f]) for f in w["ids"]], "ranges": w["ranges"],
                         "align": {"s": w["align"].s, "R": r(w["align"].R), "t": r(w["align"].t)}} for w in st.raw]}


def parse_args(argv=None):
    ap = argparse.ArgumentParser(prog="python -m live.run", description="PATCHWORK-LIVE L0: replay a session as a live stream")
    ap.add_argument("--session", required=True, type=Path, help="contract session folder (export/<region>/<session_id>)")
    ap.add_argument("--method", required=True, help="recon.eval method code (SYN-PTS on CPU; FF-MA, FF-VG, ... on the GPU server)")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--preset", default=DEFAULT_PRESET, help="preview (default; also: default, fast) | balanced | precise | custom")
    ap.add_argument("--sensitivity", type=float, help="0..1 (overrides the preset's)")
    ap.add_argument("--degree", type=float, help="0..1 (overrides the preset's)")
    ap.add_argument("--window", type=int, help="keyframes per call N (default from degree)")
    ap.add_argument("--stride", type=int, help="new keyframes between calls S (default N/2)")
    ap.add_argument("--truth", type=Path, help="synthetic truth .npz (SYN-* methods and the point accuracy comparison)")
    ap.add_argument("--drop", type=float, default=0.0, help="fraction of frames dropped by the source (fault injection)")
    ap.add_argument("--spike-prob", type=float, default=0.0, help="fraction of frames delayed by --spike-s")
    ap.add_argument("--spike-s", type=float, default=0.0)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--realtime", action="store_true", help="sleep to release frames at wall-clock pace (default: virtual clock)")
    ap.add_argument("--runner", default="worker", choices=("worker", "resident", "inproc"),
                    help="worker = new process per call (P0 path); resident = one server process, model loaded once; inproc = this process")
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--no-batch", action="store_true", help="skip the offline (one-call) comparison")
    ap.add_argument("--max-frames", type=int)
    ap.add_argument("--overflow", default="coarsen", choices=("coarsen", "evict_low_conf"))
    ap.add_argument("--max-points", type=int)
    ap.add_argument("--align", default="centres+depth", choices=ALIGN_MODES, help="window -> map Sim3 rule")
    ap.add_argument("--keep-outputs", action="store_true", help="keep each call's staging folder and method_out")
    ap.add_argument("--warm-start", type=int, default=0, metavar="K", help="first map from K keyframes (2..N), window grows to N; 0 = off")
    ap.add_argument("--late-policy", default="wait", choices=("wait", "drop"), help="when processing falls behind: queue (wait) or drop stale")
    ap.add_argument("--late-frame-s", type=float, default=1.0, help="drop: discard frames delayed more than this (s)")
    ap.add_argument("--no-prewarm", action="store_true", help="resident: no warm-up inference before the stream")
    ap.add_argument("--weights", help="alternative weights for the wrapper (e.g. facebook/map-anything-apache)")
    ap.add_argument("--call-timeout", type=float, default=900.0, help="seconds per window call")
    ap.add_argument("--load-timeout", type=float, default=1800.0, help="resident: seconds for start + model load (+ weight download)")
    ap.add_argument("--syn-world", choices=("fixed", "per_call"), help="SYN-* methods: PW_SYN_WORLD (per_call = a different world per call)")
    ap.add_argument("--syn-warp", help="SYN-PTS: PW_SYN_WARP=a,b (per-window depth scale sd, tilt sd: a non-Sim3 window error)")
    ap.add_argument("--input-long-side", type=int, help="model input long side, px, multiple of 14 (default from degree; 0 = wrapper default)")
    ap.add_argument("--diag", action="store_true", help="evaluation only: oracle stitching, per-window errors, alignment replay, harness call")
    ap.add_argument("--t2", action="store_true", help="hold the harness's evaluation frames out of the stream and write <out>/t2_input for live.refine")
    ap.add_argument("--anchors", type=int, default=0, metavar="A", help="A of the N window frames are much older keyframes that see the same place; 0 = off")
    ap.add_argument("--t2-segments", action="store_true", help="refine finished segments beside the stream (T1 first, T2 in the idle time); holds the evaluation frames out")
    ap.add_argument("--seg-keyframes", type=int, default=SegmentSettings.keyframes, help="keyframes per segment (closes at the next map update)")
    ap.add_argument("--seg-max-s", type=float, default=SegmentSettings.max_s, help="also close a segment that spans this many seconds; 0 = off")
    ap.add_argument("--seg-overlap", type=int, default=SegmentSettings.overlap, help="keyframes a segment shares with the one before it")
    ap.add_argument("--t2-steps", type=int, default=SegmentSettings.steps, help="optimisation steps per segment")
    ap.add_argument("--t2-chunk", type=int, default=SegmentSettings.chunk, help="steps between two hand-backs of the GPU; 0 = never interrupted")
    ap.add_argument("--t2-backend", default="auto", choices=("auto", "gsplat", "stub"))
    ap.add_argument("--t2-model", default=STUB_MODEL, help="stub only: modelled setup_s,ms_per_step,finish_s")
    ap.add_argument("--t1-model-s", type=float, help="examples / tests: modelled seconds of a full window call instead of the measured time")
    ap.add_argument("--export-gaussians", action="store_true", help="write the refined segments as .ply / .spz to <out>/_stage_gaussians (never uploaded)")
    ap.add_argument("--no-page", action="store_true", help="no timeline.html")
    ap.add_argument("--label", help="free label stored in the result (GPU stage: run name)")
    options.add(ap)
    return ap.parse_args(argv)


def main(argv=None) -> int:
    a = parse_args(argv)
    if a.syn_world:
        os.environ["PW_SYN_WORLD"] = a.syn_world
    if a.syn_warp:
        os.environ["PW_SYN_WARP"] = a.syn_warp
    r = run(a.session, a.method, a.out, a.preset, a.sensitivity, a.degree, a.window, a.stride, a.truth, a.drop, a.spike_prob, a.spike_s,
            a.seed, a.realtime, a.runner, a.device, not a.no_batch, not a.no_page, a.max_frames, a.overflow, a.max_points, a.keep_outputs, a.align,
            a.warm_start, a.late_policy, a.late_frame_s, not a.no_prewarm, a.weights, a.call_timeout, a.load_timeout, a.label,
            a.input_long_side, a.diag, **options.settings_kw(a), send_max_points=a.send_max_points, send_format=a.send_format, t2=a.t2, anchors=a.anchors,
            segments=SegmentSettings(keyframes=a.seg_keyframes, overlap=a.seg_overlap, steps=a.t2_steps, max_s=a.seg_max_s, chunk=a.t2_chunk) if a.t2_segments else None,
            t2_backend=a.t2_backend, t2_model=a.t2_model, t1_model_s=a.t1_model_s, export_gaussians=a.export_gaussians)["result"]
    t = r["telemetry"]
    print(f"[live] {r['keyframes']['n_keyframes']} keyframes, {t.get('n_updates', 0)} updates, map {r['map'] and r['map']['n_points']} points")
    if t.get("n_updates"):
        print(f"[live] first map {t['first_map_s']['virtual']:.2f} s (virtual), latency median {t['latency_s']['median']:.2f} s")
        b = r["server_breakdown"]["newest_frame"]
        if b:
            print("[live] server share, newest frame, median s: " + " ".join(f"{k}={b[k]['median']:.2f}" for k in ("server", *breakdown.PARTS) if b[k]["median"] >= 0.005))
        if r["previews"]:
            q, fp = r["preview_quality"], r["server_breakdown"]["first_points"]
            print(f"[live] previews: {q['n_previews']} ({q['n_failed']} failed), first points of the newest frame after {fp['newest_frame']['median']:.2f} s (median)")
    print(f"[live] window {r['settings']['window']['window']} stride {r['settings']['window']['stride']}, accel: {accel_text(r['accel'])}")
    if r.get("resident"):
        rs = r["resident"]
        print(f"[live] resident: load {rs.get('load_s')} s, warm-up {rs.get('warmup_s')} s, first infer {rs.get('first_call_infer_s')} s, "
              f"later infer median {rs.get('later_infer_median_s')} s, restarts {rs.get('restarts')}")
    t2s = r.get("t2_segments")
    if t2s:
        f = lambda v: "-" if v is None else f"{v:.2f}"  # noqa: E731
        print(f"[live] T2 segments ({t2s['seconds_are']}): " + "; ".join(f"#{s['index']} {len(s['new_ids'])} kf, work {f(s['work_s'])} s, latency {f(s['t2_latency_s'])} s"
              + (f" FAILED {s['error']}" if s["error"] else "") for s in t2s["segments"]))
        print(f"[live] T1 delay by T2: median {f(t2s['t1_delay']['median_s'])} s, max {f(t2s['t1_delay']['max_s'])} s; lane asked {f(t2s['load'].get('asked_total'))}")
    if r["late"].get("policy") == "drop":
        print(f"[live] late policy drop: {r['late']['n_frames_dropped_late']} frames, {r['late']['n_keyframes_dropped']} keyframes dropped")
    if r.get("realtime_loss"):
        print("[live] realtime loss: " + json.dumps({k: v for k, v in r["realtime_loss"].items() if k != "note"}))
    dg = r.get("diagnosis") or {}
    if dg:
        print("[live] diagnosis: " + (dg.get("error") or json.dumps({**{k: (dg.get(k) or {}).get("ate_pct") for k in ("live", "oracle", "batch", "batch_piecewise")},
              "replay": {k: v.get("ate_pct") for k, v in dg["align_replay"].items()},
              "harness_equivalent": ((dg.get("harness_equivalent") or {}).get("trajectory") or {}).get("ate_pct")})))
    print(f"[live] -> {a.out / 'live_run.json'}")
    bad_t2 = t2s and (t2s.get("evaluation_error") or any(s["error"] for s in t2s["segments"]) or any(w["n_failed"] for w in t2s.get("whole", [])))
    return 0 if r["failures"] == 0 and not bad_t2 else 3


if __name__ == "__main__":
    sys.exit(main())
