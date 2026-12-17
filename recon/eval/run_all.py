"""P0 evaluation orchestrator: sessions -> methods x durations -> metrics -> JSON + CSV.

    python -m recon.eval run --sessions <export root or one session> --out <results root> \
        [--methods FF-MA,FF-DA3,FF-VG,FF-PI3] [--durations 15,30,60] [--gt-root <gt_lidar root>] \
        [--ttpo off|full|split] [--heldout-pose interp|ref_sim3,ttpo] [--heldout-pose-primary ref_sim3|interp]
        [--eval-register auto|off] [--run-sfm] [--b1-init FF-VG]

Per session: validate (contracts) -> choose the pose reference (S: derived/sfm_*, A: device
poses) -> optional reference SfM -> session alignment to ground-truth ENU (once) -> for each
duration: split (held-out rule), stage only the input frames, leak check -> for each method:
worker subprocess in the method's environment (timeout = TIMEOUT) -> metrics.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

import numpy as np
from PIL import Image

from contracts import conventions as cv
from recon.eval import geo_align, heldout, splits
from recon.eval.gaussians import POINTS_TO_GAUSSIANS_RULE, Gaussians, scale_intrinsics
from recon.eval.methods import BASELINES, EXPLORE, PHASE1, all_specs
from recon.eval.methods.gsplat_train import REFINE_INITS, expand_refine_configs, parse_refine_config
from recon.eval.methods.base import MethodOutput
from recon.eval.metrics import appearance as ap
from recon.eval.metrics import geometry as gm
from recon.eval.metrics import pose as pm
from recon.eval.metrics.resources import env_info, file_mib
from recon.eval.results import get, new_result, write_csv, write_result
from recon.eval.session import Session, find_sessions, load_session

TIMEOUTS_S = {"feedforward": 600, "baseline_B1": 1800, "baseline_B2": 14400, "synthetic": 600, "explore": 1800}
EMPTY_MIN_GAUSSIANS = 1000
EMPTY_BLANK_FRACTION = 0.95
REPEAT_SCENES = {"S1", "S2", "S3", "S4"}
INPUT_VIEW_SANITY_DB = 12.0  # gross pose/intrinsics convention errors render ~6-10 dB
REPO = Path(__file__).resolve().parents[2]


def python_for_env(env: str) -> str:
    v = os.environ.get(f"PATCHWORK_PY_{env.upper()}")
    if v:
        return v
    root = os.environ.get("PATCHWORK_VENVS")
    if root and (Path(root) / env / "bin" / "python").exists():
        return str(Path(root) / env / "bin" / "python")
    return sys.executable


def stage_inputs(sess: Session, split: splits.Split, stage: Path) -> Path:
    inp = stage / "input"
    if inp.exists():
        shutil.rmtree(inp)
    inp.mkdir(parents=True)
    for fid in split.input_ids:
        src = sess.rgb[fid]
        dst = inp / src.name
        try:
            dst.symlink_to(src.resolve())
        except OSError:
            shutil.copy(src, dst)
    files = sorted(inp.iterdir())
    # leak guard: by id and by content (QA A10)
    staged_ids = [int(p.stem) for p in files]
    splits.assert_no_leak(staged_ids, split.heldout_ids, files, [sess.rgb[h] for h in split.heldout_ids])
    if set(staged_ids) != set(split.input_ids):
        raise splits.LeakError("staging folder does not hold exactly the input frames")
    return inp


def assert_sfm_clean(ref, split: splits.Split) -> None:
    """R1 (QA 3): an SfM folder used as B1/B2 INPUT must not have registered a held-out frame. Folders made by this
    harness leave the held-out candidates out, but a ``derived/sfm_*`` from another route might not."""
    leaked = sorted(set(int(i) for i in ref.ids) & set(int(i) for i in split.heldout_ids))
    if leaked:
        raise splits.LeakError(f"LEAK_SFM_INCLUDES_HELDOUT: {ref.folder.name} registers held-out frames {leaked[:8]}"
                               f"{' ...' if len(leaked) > 8 else ''} ({len(leaked)} of {len(split.heldout_ids)}); "
                               "rebuild it with --run-sfm in a new session copy or remove the folder")


def assert_not_eval_sfm(ref) -> None:
    """T-019: an evaluation-only registration (derived/sfm_eval_*, held-out frames registered) must never be a method,
    B1 or B2 input. session.py keeps such folders out of ``sess.sfm``; this is the second lock at the hand-over point."""
    from recon.eval.session import EVAL_SFM_PREFIX, EVAL_SFM_PURPOSE

    if ref is not None and (Path(ref.folder).name.startswith(EVAL_SFM_PREFIX) or (ref.meta or {}).get("purpose") == EVAL_SFM_PURPOSE):
        raise splits.LeakError(f"LEAK_EVAL_SFM_AS_INPUT: {Path(ref.folder).name} is an evaluation-only registration "
                               "(held-out frames inside); it is never handed to a method")


# ------------------------------------------------------------------ T-019: held-out placement (primary = ref_sim3)
HELDOUT_PRIMARY_DEFAULT = "ref_sim3"
HELDOUT_PRIMARY_CHOICES = ("ref_sim3", "interp")
APPEARANCE_KEYS = ("psnr_db", "ssim", "lpips_alex", "hole_pct", "psnr_cc_db")
HELDOUT_STATUS_NOTES = {
    "OK": "every held-out frame placed at its reference pose through the input-frame Sim3",
    "NO_REFERENCE": "no pose reference for this session: no Sim3, no reference placement",
    "SIM3_DEGENERATE": "input-frame camera centres spread below the pose-metric minimum: the Sim3 is not determined",
    "SIM3_FAILED": "Sim3 could not be fitted (fewer than 3 input frames with a reference pose, or a non-finite result)",
    "HELDOUT_REF_MISSING": "some held-out frames have no reference pose (S path: the reference SfM leaves them out and the "
                           "evaluation-only registration is missing or failed)",
}
HELDOUT_PLACEMENT_PARAMS = {
    "primary_default": HELDOUT_PRIMARY_DEFAULT,
    "ref_sim3": "reference c2w of held-out frame k through the inverse of a Sim3 (method -> reference, Umeyama on camera centres, "
                "pose-metric min_spread) fitted on INPUT frames only; held-out frames never enter the fit (T-019 = p0_eval 5.4-4(c) SA8 promoted)",
    "interp": "SLERP / linear midpoint of the method poses of k-1, k+1 (p0_eval 5.4-1), reported as interp_* (secondary)",
    "intrinsics": "mean of the neighbours' method intrinsics, both placements",
    "failure": "Sim3 degenerate / failed / no reference / held-out reference missing -> primary values empty + heldout_pose_status; "
               "the protocol's failure handling (truncation imputation) decides the value used",
}


def placement_min_spread(ref_poses: Optional[dict], ref_points, metric_ref: bool, ids) -> float:
    """Same min_spread rule as the pose metrics (degenerate baseline)."""
    if metric_ref:
        return 0.5
    if ref_points is not None and len(ref_points) and ref_poses:
        c = np.stack([ref_poses[f][:3, 3] for f in ids if f in ref_poses]) if any(f in ref_poses for f in ids) else None
        if c is not None:
            return 0.1 * float(np.median(np.linalg.norm(ref_points - c.mean(0), axis=1)))
    return 0.0


def placement_sim3(ids, T_est, ref_poses: Optional[dict], split: splits.Split, min_spread: float = 0.0):
    """(alignment dict or None, status, info): Sim3 method -> reference fitted on INPUT frames only (T-019).
    Held-out frames are removed explicitly, even when a method returns poses for them."""
    held = set(int(h) for h in split.heldout_ids)
    if not ref_poses:
        return None, "NO_REFERENCE", {"n_frames": 0}
    inputs = set(int(i) for i in split.input_ids)
    use = [f for f in ids if int(f) in inputs and int(f) not in held and f in ref_poses]
    info = {"frames": "input frames only (held-out excluded)", "n_frames": len(use), "frame_ids": [int(f) for f in use],
            "min_spread": float(min_spread)}
    if len(use) < 3:
        return None, "SIM3_FAILED", info
    Te = np.stack([T_est[list(ids).index(f)] for f in use])
    Tr = np.stack([ref_poses[f] for f in use])
    try:
        al = pm.align(Te, Tr, "sim3", min_spread)
    except Exception as exc:  # noqa: BLE001
        info["error"] = f"{type(exc).__name__}: {exc}"
        return None, "SIM3_FAILED", info
    d = al.as_dict()
    res = np.linalg.norm(al.apply_points(Te[:, :3, 3]) - Tr[:, :3, 3], axis=1)
    info.update({"scale": float(al.s), "degenerate": bool(al.degenerate), "centre_rmse": float(np.sqrt(np.mean(res ** 2)))})
    if al.degenerate:
        return None, "SIM3_DEGENERATE", info
    if not (np.isfinite(al.s) and al.s > 0 and np.all(np.isfinite(al.R)) and np.all(np.isfinite(al.t))):
        return None, "SIM3_FAILED", info
    return d, "OK", info


def appearance_record(primary: str, place_status: str, summ_i: dict, summ_r: Optional[dict], ref_source: Optional[str],
                      sim3_info: dict, missing_ref: list, renderer: str) -> dict:
    """appearance.* of one run: primary values (psnr_db ... psnr_cc_db) from the chosen placement, interp_* and ref_sim3_*
    always beside them (T-019)."""
    ok_r = place_status == "OK" and summ_r is not None
    prim = (summ_r if ok_r else None) if primary == "ref_sim3" else summ_i
    status = (place_status if not ok_r else "OK") if primary == "ref_sim3" else "OK"
    app = {"heldout_pose_primary": primary, "heldout_pose_status": status, "heldout_pose_status_note": HELDOUT_STATUS_NOTES.get(status, status),
           "ref_sim3_status": place_status if (place_status != "OK" or ok_r) else "SIM3_FAILED",
           "heldout_init": "ref_sim3_input_sim3" if primary == "ref_sim3" else "neighbor_interp_mid",
           "heldout_ref_source": ref_source, "heldout_ref_missing": [int(h) for h in missing_ref], "heldout_sim3": sim3_info,
           "heldout_placement_params": HELDOUT_PLACEMENT_PARAMS,
           "ttpo": "off", "heldout_leak": False, "renderer": renderer, "eval_long_side_px": heldout.EVAL_LONG_SIDE}
    for k in APPEARANCE_KEYS:
        app[k] = (prim or {}).get(k)
        app["interp_" + k] = summ_i.get(k)
        app["ref_sim3_" + k] = (summ_r or {}).get(k) if ok_r else None
    app["n_frames"] = (prim or {}).get("n_frames", 0)
    app["interp_n_frames"] = summ_i.get("n_frames")
    app["ref_sim3_n_frames"] = (summ_r or {}).get("n_frames") if ok_r else 0
    app["lpips_status"] = summ_i.get("lpips_status")
    return app


def heldout_reference(sess: Session, ref_name: Optional[str], ref_poses: dict, metric_ref: bool, split: splits.Split, a) -> dict:
    """{"poses": {held-out id: reference c2w}, "source", "info"} for the ref_sim3 placement (T-019).

    1. the pose reference itself (A path device poses; DL3DV's own model covers every frame);
    2. an evaluation-only registration ``derived/sfm_eval_*`` made on this reference (S path: the reference SfM leaves the
       held-out frames out, p0_eval 4.2-5);
    3. with --eval-register auto: make that registration now (pycolmap, the reference model fixed).
    Whatever is still missing is reported; evaluate() then leaves the primary value empty (HELDOUT_REF_MISSING)."""
    held = [int(h) for h in split.heldout_ids]
    if not ref_poses:
        return {"poses": {}, "source": None, "info": {"status": "NO_REFERENCE"}}
    poses = {h: ref_poses[h] for h in held if h in ref_poses}
    missing = [h for h in held if h not in poses]
    info: dict = {"from_reference": sorted(poses)}
    source = f"reference:{ref_name}"
    if not missing or metric_ref:
        info["missing"] = missing
        return {"poses": poses, "source": source, "info": info}
    base = next((v for v in sess.sfm.values() if f"sfm_{v.tool}_{v.tool_version}" == ref_name), None)
    if base is None:
        info["missing"] = missing
        return {"poses": poses, "source": source, "info": info}
    ev = next((v for v in sess.sfm_eval.values() if (v.meta or {}).get("base_ref") == base.folder.name), None)
    if ev is None and getattr(a, "eval_register", "auto") == "auto":
        try:
            from recon.eval import sfm

            reg = sfm.register_heldout_for_eval(sess, base, split)
            info["eval_register"] = {"per_frame": reg["per_frame"], "failed": reg["failed"], "folder": reg["folder"]}
            if reg["poses"]:
                from recon.eval.session import load_sfm

                ev = load_sfm(Path(reg["folder"]))
        except Exception as exc:  # noqa: BLE001 - the secondary interp value still stands
            info["eval_register_error"] = f"{type(exc).__name__}: {exc}"
    if ev is not None:
        ep = ev.pose_of()
        common = [i for i in base.ids if i in ep]
        dev = max((float(np.abs(ep[i] - ref_poses[i]).max()) for i in common), default=np.inf)
        if dev > 1e-5 * max(1.0, float(np.abs(base.T[:, :3, 3]).max())):
            info["eval_ref_mismatch"] = f"{ev.folder.name}: input poses differ from {base.folder.name} by {dev:.3g}: not used"
        else:
            got = [h for h in missing if h in ep]
            poses.update({h: ep[h] for h in got})
            info["from_eval_register"] = got
            source = f"reference:{ref_name}+{ev.folder.name}"
    info["missing"] = [h for h in held if h not in poses]
    return {"poses": poses, "source": source, "info": info}


def pose_reference(sess: Session, prefer: Optional[str] = None):
    """(name, {frame_id: T}, sparse points or None, metric?)"""
    if sess.path_kind == "A":
        return f"device_{sess.pose_source}", {i: T for i, T in zip(sess.frame_ids, sess.device_T)}, None, True
    order = [prefer] if prefer else []
    order += ["glomap", "colmap"] + [k for k in sess.sfm if not k.startswith("sfm_")]
    for k in order:
        if k and k in sess.sfm:
            ref = sess.sfm[k]
            return f"sfm_{ref.tool}_{ref.tool_version}", ref.pose_of(), ref.points, False
    return None, {}, None, False


def truth_for(a, session_id: str) -> Optional[Path]:
    """--truth is one .npz (single synthetic session) or a folder of <session_id>.npz (T-011 C3: many sessions)."""
    if not a.truth:
        return None
    p = Path(a.truth)
    return p / f"{session_id}.npz" if p.is_dir() else p


def run_worker(code: str, spec, inp: Path, out: Path, a, config: str, repeats: int, extra: list[str], truth: Optional[Path] = None) -> dict:
    py = python_for_env(spec.env)
    cmd = [py, "-m", "recon.eval.worker", "--method", code, "--input", str(inp), "--out", str(out),
           "--config", config, "--repeats", str(repeats), "--device", a.device] + extra
    truth = truth if truth is not None else (Path(a.truth) if a.truth else None)
    if truth:
        cmd += ["--truth", str(truth)]
    w = a.weights.get(code)
    if w:
        cmd += ["--weights", w]
    key = "baseline_" + code if spec.kind == "baseline" else spec.kind
    timeout = a.timeout if a.timeout is not None else TIMEOUTS_S.get(key, 600)
    env = dict(os.environ, PYTHONPATH=str(REPO) + os.pathsep + os.environ.get("PYTHONPATH", ""))
    t0 = time.time()
    try:
        proc = subprocess.run(cmd, cwd=str(REPO), env=env, timeout=timeout * max(1, repeats) + 120, capture_output=True, text=True)
    except subprocess.TimeoutExpired:
        return {"status": "TIMEOUT", "error": f"> {timeout} s", "wall_s": time.time() - t0}
    st = out / "status.json"
    if not st.is_file():
        return {"status": "CRASH", "error": (proc.stderr or proc.stdout)[-3000:], "wall_s": time.time() - t0}
    s = json.loads(st.read_text())
    s["wall_s"] = time.time() - t0
    if s.get("status") == "OK" and s.get("timing_s", {}).get("total_warm", 0) > timeout:
        s["status"] = "TIMEOUT"
    (out / "worker_log.txt").write_text((proc.stdout or "")[-20000:] + "\n--- stderr ---\n" + (proc.stderr or "")[-20000:])
    return s


POSE_VALUE_KEYS = ("ate_sim3", "ate_pct", "ate_spread_ratio", "are_deg", "rpe_1s", "rpe_1f", "sim3_scale", "ate_se3_m", "scale_err_pct", "degenerate")
POSE_GIVEN_TEXT = "입력 자세 — 비교 불가"


def mark_pose_given(pmx: dict, flags: list) -> dict:
    """P-07 (5): the model was handed the device poses (C-pose), so its output poses are the input poses.
    ATE/ARE/RPE would be ~0 and must not be read, ranked or highlighted. The numbers are kept only under
    ``values_not_comparable`` for debugging; the alignment (needed by the geometry metrics) stays."""
    kept = {k: v for k, v in pmx.items() if k not in POSE_VALUE_KEYS}
    kept["pose_given_as_input"] = True
    kept["comparable"] = False
    kept["display"] = POSE_GIVEN_TEXT
    kept["values_not_comparable"] = {k: pmx[k] for k in POSE_VALUE_KEYS if k in pmx}
    flags.append("POSE_GIVEN_AS_INPUT: " + POSE_GIVEN_TEXT + " (ATE/ARE/RPE excluded from best and ranking)")
    return kept


def evaluate(sess: Session, split: splits.Split, mo: MethodOutput, ref_name, ref_poses, ref_points, metric_ref: bool,
             r: dict, run_dir: Path, a, align_info: Optional[dict], gt, heldout_ref: Optional[dict] = None) -> None:
    """``heldout_ref`` = {"poses": {held-out id: reference c2w}, "source": str} (T-019; default: the held-out frames found
    in ``ref_poses``). Only the held-out reference poses come from it; the placement Sim3 uses ``ref_poses`` of INPUT frames."""
    flags = r["flags"]
    # ------------------------------------------------------------ pose
    T_est = mo.c2w
    ids = mo.frame_ids
    if set(ids) != set(split.input_ids):
        flags.append("OUTPUT_FRAMES_DIFFER_FROM_INPUT")
    pose_align = None
    if ref_poses:
        try:
            pairs = pm.associate_by_id(ids, [i for i in ids if i in ref_poses])
            sel = [ids[i] for i, _ in pairs]
            Te = np.stack([T_est[ids.index(f)] for f in sel])
            Tr = np.stack([ref_poses[f] for f in sel])
            tt = np.array([sess.t[sess.frame_ids.index(f)] for f in sel])
            if metric_ref:
                min_spread = 0.5
            elif ref_points is not None and len(ref_points):
                min_spread = 0.1 * float(np.median(np.linalg.norm(ref_points - Tr[:, :3, 3].mean(0), axis=1)))
            else:
                min_spread = 0.0
            pmx = pm.pose_metrics(Te, Tr, tt, rpe_dt=1.0, min_spread=min_spread, metric_reference=metric_ref)
            pmx["reference"] = ref_name
            pmx["n_reference_missing"] = len(ids) - len(sel)
            flags += pmx.pop("flags")
            pose_align = pmx["alignment"]
            if r.get("config") == "C-pose":
                pmx = mark_pose_given(pmx, flags)
            r["pose"] = pmx
        except pm.AssociationError as exc:
            r["pose"] = {"reference": ref_name, "error": str(exc)}
            flags.append("POSE_REFERENCE_INCOMPLETE")
    else:
        r["pose"] = {"reference": None, "note": "no reference (S path without SfM yet)"}
    if r.get("config") == "C-pose" and not r["pose"].get("pose_given_as_input"):
        r["pose"].update({"pose_given_as_input": True, "comparable": False, "display": POSE_GIVEN_TEXT})
    # ------------------------------------------------------------ appearance (held-out)
    # T-019 (user decision 2026-12-17): the PRIMARY held-out placement is ref_sim3 = the reference pose of frame k moved into
    # the method world by the inverse of a Sim3 fitted on INPUT frames only (p0_eval 5.4-4(c) SA8 promoted); the
    # neighbour-midpoint placement (5.4-1) stays as the secondary ``interp_*`` values. --heldout-pose-primary interp
    # restores the old primary. A run whose Sim3 cannot be fitted (degenerate / failed / no reference) or whose held-out
    # frames have no reference pose gets EMPTY primary values and a status flag; the protocol's failure rule decides.
    from recon.eval.render import make_renderer

    primary = getattr(a, "heldout_pose_primary", HELDOUT_PRIMARY_DEFAULT)
    render, rname = make_renderer(mo.gaussians, a.renderer if a.renderer != "auto" else None)
    pos = {f: T for f, T in zip(ids, T_est)}
    kk = {f: k for f, k in zip(ids, mo.intrinsics)}
    href = heldout_ref if heldout_ref is not None else {"poses": {h: ref_poses[h] for h in split.heldout_ids if h in (ref_poses or {})},
                                                        "source": f"reference:{ref_name}" if ref_name else None}
    sim3, place_status, sim3_info = placement_sim3(ids, T_est, ref_poses, split, placement_min_spread(ref_poses, ref_points, metric_ref, ids))
    missing_ref = [h for h in split.heldout_ids if h not in (href.get("poses") or {})]
    if place_status == "OK" and missing_ref:
        place_status = "HELDOUT_REF_MISSING"
    pairs, pairs_ref = [], []
    rdir = run_dir / "renders"
    rdir.mkdir(parents=True, exist_ok=True)
    blank, blank_ref = [], []
    split_scores = []
    hp_frames = []  # T-018: held-out pose diagnostics (only with --heldout-pose beyond interp)
    hp_modes = getattr(a, "heldout_pose_modes", ["interp"])
    for n_h, h in enumerate(split.heldout_ids):
        if h not in split.neighbours:
            flags.append(f"HELDOUT_{h}_NO_NEIGHBOURS")
            continue
        fa, fb = split.neighbours[h]
        if fa not in pos or fb not in pos:
            flags.append(f"HELDOUT_{h}_NEIGHBOUR_POSE_MISSING")
            continue
        Th = heldout.interpolate_pose(pos[fa], pos[fb], 0.5)
        k = heldout.mean_intrinsics([kk[fa], kk[fb]])
        gt_img, (W, H), (sx, sy) = heldout.load_eval_image(sess.rgb[h])
        ke = scale_intrinsics(k, sx, sy)
        img, alpha = render(Th, ke, gt_img.shape[1], gt_img.shape[0])
        blank.append(float(np.mean(alpha < 0.5)))
        img_r = None
        if place_status == "OK":
            from recon.eval.heldout_diag import ref_pose_in_model

            Tr = ref_pose_in_model(href["poses"][h], sim3)
            img_r, alpha_r = render(Tr, ke, gt_img.shape[1], gt_img.shape[0])
            blank_ref.append(float(np.mean(alpha_r < 0.5)))
            pairs_ref.append((h, img_r, gt_img, alpha_r))
        if a.ttpo != "off":
            scene = float(np.median(np.linalg.norm(mo.gaussians.means - Th[:3, 3], axis=1)))
            if a.ttpo == "full":
                Tt = heldout.ttpo(mo.gaussians, Th, ke, gt_img, None, scene, device=a.device)
                img_t, _ = render(Tt, ke, gt_img.shape[1], gt_img.shape[0])
                split_scores.append({"frame_id": h, "psnr_db": ap.psnr(img_t, gt_img), "ssim": ap.ssim(img_t, gt_img)})
            else:
                L, R = heldout.half_masks(*gt_img.shape[:2])
                sR, sL = heldout.score_masks(*gt_img.shape[:2])
                vals = []
                for fit, score in ((L, sR), (R, sL)):
                    Tt = heldout.ttpo(mo.gaussians, Th, ke, gt_img, fit, scene, device=a.device)
                    img_t, _ = render(Tt, ke, gt_img.shape[1], gt_img.shape[0])
                    vals.append((ap.psnr(img_t, gt_img, mask=score), ap.ssim(img_t, gt_img, mask=score)))
                split_scores.append({"frame_id": h, "psnr_db": float(np.mean([v[0] for v in vals])), "ssim": float(np.mean([v[1] for v in vals]))})
        pairs.append((h, img, gt_img, alpha))
        if len(hp_modes) > 1:
            hp_frames.append({"h": h, "fa": fa, "fb": fb, "T_interp": Th, "k_eval": ke, "gt": gt_img, "img": img})
        if n_h < a.save_renders:
            # <id>_render.png = the PRIMARY render (QA re-measures the scored PSNR from it); the other placement beside it
            first, second = (img_r, img) if primary == "ref_sim3" else (img, img_r)
            if first is not None:
                Image.fromarray((np.clip(first, 0, 1) * 255).round().astype(np.uint8)).save(rdir / f"{h:06d}_render.png")
            other = "interp" if primary == "ref_sim3" else "ref_sim3"
            if second is not None:
                Image.fromarray((np.clip(second, 0, 1) * 255).round().astype(np.uint8)).save(rdir / f"{h:06d}_render_{other}.png")
            Image.fromarray((gt_img * 255).round().astype(np.uint8)).save(rdir / f"{h:06d}_gt.png")
    lp_dev = a.device if a.device != "cpu" else "cpu"
    rows, summ = ap.score_frames(pairs, use_lpips=a.lpips, lpips_device=lp_dev)
    rows_r, summ_r = ap.score_frames(pairs_ref, use_lpips=a.lpips, lpips_device=lp_dev) if pairs_ref else ([], None)
    by_id_r = {x.frame_id: x for x in rows_r}
    prim_rows = rows_r if primary == "ref_sim3" else rows
    with open(run_dir / "per_frame.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["frame_id", "psnr_db", "ssim", "lpips_alex", "hole_pct", "psnr_cc_db", "heldout_pose",
                    "interp_psnr_db", "interp_ssim", "interp_lpips_alex", "interp_hole_pct", "interp_psnr_cc_db",
                    "ref_sim3_psnr_db", "ref_sim3_ssim", "ref_sim3_lpips_alex", "ref_sim3_hole_pct", "ref_sim3_psnr_cc_db"])
        prim_by_id = {x.frame_id: x for x in prim_rows}
        for x in rows:
            p_ = prim_by_id.get(x.frame_id)
            y = by_id_r.get(x.frame_id)
            w.writerow([x.frame_id] + ([p_.psnr_db, p_.ssim, p_.lpips_alex, p_.hole_pct, p_.psnr_cc_db] if p_ else [None] * 5) + [primary]
                       + [x.psnr_db, x.ssim, x.lpips_alex, x.hole_pct, x.psnr_cc_db]
                       + ([y.psnr_db, y.ssim, y.lpips_alex, y.hole_pct, y.psnr_cc_db] if y else [None] * 5))
    app = appearance_record(primary, place_status, summ, summ_r, href.get("source"), sim3_info, missing_ref, rname)
    if app["heldout_pose_status"] != "OK" and primary == "ref_sim3":
        flags.append(f"{app['heldout_pose_status']}: primary held-out appearance (ref_sim3) left empty, interp_* reported "
                     f"({app['heldout_pose_status_note']}); p0_eval failure handling decides the value used")
    if a.ttpo != "off":
        app["ttpo_" + a.ttpo] = {"psnr_db": float(np.mean([s["psnr_db"] for s in split_scores])) if split_scores else None,
                                 "ssim": float(np.mean([s["ssim"] for s in split_scores])) if split_scores else None,
                                 "heldout_leak": a.ttpo == "full", "params": heldout.TTPO_PARAMS}
    if len(hp_modes) > 1:
        app["heldout_pose_diag"] = heldout_pose_diagnostics(mo, render, hp_frames, pose_align, ref_poses, hp_modes, run_dir, a, flags)
    r["appearance"] = app
    blank_p = blank_ref if (primary == "ref_sim3" and blank_ref) else blank
    if blank_p and np.mean([b >= EMPTY_BLANK_FRACTION for b in blank_p]) == 1.0:
        r["status"] = "EMPTY"
        flags.append("EMPTY: every held-out render is >= 95 % blank")
    # ------------------------------------------------------------ sanity: input views must re-render well
    sanity_and_diagnostics(sess, mo, ids, pos, kk, render, rname, r, flags, a, run_dir)
    # ------------------------------------------------------------ geometry
    r["geometry"] = geometry_for(mo, pose_align, align_info, gt, flags)


def heldout_pose_diagnostics(mo: MethodOutput, render, frames: list, pose_align: Optional[dict], ref_poses: dict, modes: list,
                             run_dir: Path, a, flags: list) -> dict:
    """T-018: the same Gaussians from the interp / ref_sim3 / ttpo held-out poses + 2D registration bound (diagnostic
    columns only; appearance.psnr_db etc. stay the interp score of p0_eval 5.4-1)."""
    from recon.eval import heldout_diag

    ttpo_fn = None
    if "ttpo" in modes:
        from recon.eval.render import gsplat_available

        if a.device != "cpu" and gsplat_available():
            ttpo_fn = lambda T0, ke, gt, scene: heldout.ttpo(mo.gaussians, T0, ke, gt, None, scene, device=a.device)  # noqa: E731
    try:
        d = heldout_diag.run(frames, render, mo.gaussians, pose_align, ref_poses or {}, modes, run_dir, use_lpips=a.lpips,
                             lpips_device=a.device if a.device != "cpu" else "cpu", ttpo_fn=ttpo_fn)
    except Exception as exc:  # noqa: BLE001 - a diagnostic must never cost the primary score
        flags.append(f"HELDOUT_POSE_DIAG_FAILED: {type(exc).__name__}: {exc}")
        return {"modes": modes, "error": f"{type(exc).__name__}: {exc}"}
    flags.append(f"HELDOUT_POSE_DIAG {d['verdict']}: {d['verdict_note']} (T-018, diagnostic; primary score unchanged)")
    return d


WRAPPER_REPROJ_PX = 2.0  # T-016: median reprojection of the wrapper's own points above this = conversion suspect
FOCAL_RATIO_TOL = 0.05
P2G_ALT_GAIN_DB = 3.0


def sanity_and_diagnostics(sess: Session, mo: MethodOutput, ids, pos, kk, render, rname, r: dict, flags: list, a,
                           run_dir: Optional[Path] = None) -> None:
    """Input-view re-render check + T-016 diagnostics (resolutions, intrinsics used, covered-pixel PSNR, holes,
    the diagnostic v2 point -> Gaussian rule, the wrapper's own reprojection error)."""
    from recon.eval.render import make_renderer

    chk = [ids[0], ids[len(ids) // 2], ids[-1]]
    diag_dir = Path(run_dir) / "diag" if run_dir is not None else None
    # the worker's pictures (model input, all-frames point renders) count against the same 2 MB per run
    dump_bytes = [sum(q.stat().st_size for q in (Path(run_dir) / "method_out").glob("diag_*.jpg")) if run_dir is not None else 0]
    alt_render = {name: make_renderer(g, a.renderer if a.renderer != "auto" else None)[0] for name, g in mo.alt_gaussians.items()}
    # T-016b: same Gaussians with every scale halved (diagnostic only): a big gain = splat footprint too large, not the pose/K
    g_half = Gaussians(mo.gaussians.means, mo.gaussians.log_scales + np.log(0.5), mo.gaussians.quats_wxyz, mo.gaussians.opacity_logit,
                       mo.gaussians.sh0, mo.gaussians.shN)
    half_render = make_renderer(g_half, a.renderer if a.renderer != "auto" else None)[0]
    per = []
    for f in chk:
        gt_img, (W, H), (sx, sy) = heldout.load_eval_image(sess.rgb[f])
        ke = scale_intrinsics(kk[f], sx, sy)
        img, alpha = render(pos[f], ke, gt_img.shape[1], gt_img.shape[0])
        cov = alpha >= 0.5
        row = {"frame_id": int(f), "psnr_db": ap.psnr(img, gt_img), "psnr_covered_db": ap.psnr(img, gt_img, mask=cov) if cov.any() else None,
               "hole_pct": float(100.0 * np.mean(~cov)), "full_wh": [int(W), int(H)], "eval_wh": [int(gt_img.shape[1]), int(gt_img.shape[0])],
               "k_full": {k: float(v) for k, v in kk[f].items()}, "k_eval": {k: float(v) for k, v in ke.items()}}
        for name, rf in alt_render.items():
            img2, _ = rf(pos[f], ke, gt_img.shape[1], gt_img.shape[0])
            row[f"psnr_alt_{name}_db"] = ap.psnr(img2, gt_img)
        if rname.startswith("cpu"):
            img_c, alpha_c = img, alpha
        else:
            from recon.eval.render import render_cpu

            img_c, alpha_c = render_cpu(mo.gaussians, pos[f], ke, gt_img.shape[1], gt_img.shape[0])
        both_c = (alpha_c >= 0.5) & cov
        row["cpu_splat_covered_db"] = ap.psnr(img_c, gt_img, mask=alpha_c >= 0.5) if (alpha_c >= 0.5).any() else None
        row["render_vs_cpu_splat_db"] = ap.psnr(img, img_c, mask=both_c) if both_c.any() else None
        img_h, alpha_h = half_render(pos[f], ke, gt_img.shape[1], gt_img.shape[0])
        cov_h = alpha_h >= 0.5
        row["psnr_scale_half_covered_db"] = ap.psnr(img_h, gt_img, mask=cov_h) if cov_h.any() else None
        input_view_probe(sess, mo, f, pos[f], kk[f], ke, gt_img, img, alpha, row, diag_dir, dump_bytes)
        per.append(row)

    def mean(key):
        v = [x[key] for x in per if x.get(key) is not None]
        return float(np.mean(v)) if v else None

    psnr_in = mean("psnr_db")
    san = {"input_view_psnr_db": psnr_in, "frames": chk, "threshold_db": INPUT_VIEW_SANITY_DB,
           "input_view_psnr_covered_db": mean("psnr_covered_db"), "input_view_hole_pct": mean("hole_pct"), "per_frame": per}
    for name in alt_render:
        san[f"input_view_psnr_alt_{name}_db"] = mean(f"psnr_alt_{name}_db")
    for key in ("cpu_points_all_psnr_covered_db", "cpu_points_own_psnr_covered_db", "gsplat_vs_cpu_points_db", "gsplat_covered_on_point_hits_db",
                "k_ref_fx_ratio", "k_ref_fy_ratio", "means_in_front_pct", "psnr_scale_half_covered_db", "cpu_splat_covered_db",
                "render_vs_cpu_splat_db"):
        san[key] = mean(key)
    san["gauss_own_nn_rel"] = mean("gauss_own_nn_rel")
    mv = [x for x in ((mo.extra.get("diagnostics") or {}).get("multiview_render") or []) if x.get("all_psnr_db") is not None]
    san["multiview_own_psnr_db"] = float(np.mean([x["own_psnr_db"] for x in mv])) if mv else None
    san["multiview_all_psnr_db"] = float(np.mean([x["all_psnr_db"] for x in mv])) if mv else None
    xv = [x for x in ((mo.extra.get("diagnostics") or {}).get("cross_view") or []) if x.get("n_pairs")]
    san["cross_view_front_5pct"] = float(np.mean([x["front_5pct"] for x in xv])) if xv else None
    san["cross_view_abs_rel_median"] = float(np.median([x["abs_rel_median"] for x in xv])) if xv else None
    san["frames"] = {"gaussians": (mo.extra.get("frames") or {}).get("gaussians", "method_world (not tagged)"),
                     "cameras": (mo.extra.get("frames") or {}).get("cameras", "method_world (not tagged)"),
                     "render": "mo.c2w + mo.intrinsics with mo.gaussians, no Sim3 (pose Sim3 is for pose metrics only)"}
    san["diag_verdict"], san["diag_verdict_note"] = diag_verdict(san, (r.get("spec") or {}).get("output", "points") == "points")
    san["diag_dump_bytes"] = dump_bytes[0]
    r["sanity"] = san
    flags.append(f"DIAG_VERDICT {san['diag_verdict']}: {san['diag_verdict_note']} (T-016b)")
    if psnr_in < INPUT_VIEW_SANITY_DB:
        cov_db = san["input_view_psnr_covered_db"]
        why = (f"; covered pixels {cov_db:.1f} dB, holes {san['input_view_hole_pct']:.0f} %: mostly holes" if cov_db is not None and cov_db >= INPUT_VIEW_SANITY_DB
               else "")
        flags.append(f"SANITY_INPUT_VIEW_PSNR_LOW ({psnr_in:.1f} dB): check pose/intrinsics conversion of this wrapper{why}")
    for name in alt_render:
        gain = san[f"input_view_psnr_alt_{name}_db"] - psnr_in
        san[f"alt_{name}_gain_db"] = float(gain)
        if gain >= P2G_ALT_GAIN_DB:
            flags.append(f"P2G_RULE_SUSPECT: point -> Gaussian rule {name} re-renders the input views {gain:.1f} dB better "
                         f"than the scored rule (T-016; scores still use the frozen rule)")
    dg = mo.extra.get("diagnostics") or {}
    wr = dg.get("wrapper")
    r["diagnostics"] = {"renderer": rname, "wrapper": wr, "point_to_gaussian": mo.extra.get("point_to_gaussian"),
                        "point_to_gaussian_alt": dg.get("point_to_gaussian_alt"), "model_hw": mo.extra.get("model_hw")}
    if wr and wr.get("reproj_px_full_median") is not None:
        ratios = [wr.get("fx_implied_ratio_median"), wr.get("fy_implied_ratio_median")]
        if wr["reproj_px_full_median"] > WRAPPER_REPROJ_PX or any(x is not None and abs(x - 1.0) > FOCAL_RATIO_TOL for x in ratios):
            flags.append(f"WRAPPER_INCONSISTENT: own points reproject {wr['reproj_px_full_median']:.1f} px (median, full frame), "
                         f"implied/reported focal {ratios[0]:.3f}/{ratios[1]:.3f} (T-016)")


DIAG_DUMP_MAX_BYTES = 2 * 2 ** 20  # per run (session x method x config x duration): input-view pictures
DIAG_OWN_OK_DB = 18.0  # own-frame points projected back onto their own frame: below this the GT and the model input differ
DIAG_GAP_DB = 3.0
DIAG_XVIEW_FRONT = 0.05  # share of other frames' points >5 % in front of this frame's own depth
DIAG_XVIEW_REL = 0.02  # median |dz|/z between frames
DIAG_MV_OK_DB = 20.0  # frame f through all frames' raw points vs its model input; own points alone reproduce it exactly
DIAG_RENDER_AGREE_DB = 20.0  # render path vs the CPU splatter on the same Gaussians, pixels both cover
DIAG_RENDER_WORSE_DB = 1.0  # ... and the render path must also be worse against GT than the CPU splatter
DIAG_NN_REL = 0.02  # median own-point -> nearest Gaussian distance / median camera-to-point distance


def k_vs_reference(sess: Session, k_full: dict, full_wh) -> Optional[dict]:
    """T-016b (D): predicted full-frame K against the session reference K (DL3DV COLMAP scaled to rgb/), same resolution."""
    ref = getattr(sess, "intrinsics", None)
    if not ref or not all(x in ref for x in ("fx", "fy", "cx", "cy")):
        return None
    sx = full_wh[0] / float(ref.get("width") or full_wh[0])
    sy = full_wh[1] / float(ref.get("height") or full_wh[1])
    rk = {"fx": ref["fx"] * sx, "fy": ref["fy"] * sy, "cx": ref["cx"] * sx, "cy": ref["cy"] * sy}
    return {"ref_full": rk, "fx_ratio": k_full["fx"] / rk["fx"], "fy_ratio": k_full["fy"] / rk["fy"],
            "cx_diff_px": k_full["cx"] - rk["cx"], "cy_diff_px": k_full["cy"] - rk["cy"],
            "note": "pred / reference at the session rgb size; a ratio r renders the scene r x magnified about the centre"}


def input_view_probe(sess: Session, mo: MethodOutput, f: int, c2w, k_full: dict, ke: dict, gt_img, img, alpha, row: dict,
                     diag_dir: Optional[Path], dump_bytes: list) -> None:
    """T-016b: renders of one input view that do not go through gsplat, so one GPU run separates the candidates:

    * own-frame points (this frame's kept points only, plain projection) vs GT: low = GT and model input differ, or the
      wrapper maps K/pose wrongly (B);
    * all Gaussian means (plain projection, nearest wins) vs GT, and vs the gsplat render: gsplat much worse than the
      plain projection = renderer path (C);
    * own frame fine but all frames together poor = other frames' points sit in front (multi-view inconsistency, E).
    """
    from recon.eval.render import render_points_cpu

    h, w = gt_img.shape[:2]
    g = mo.gaussians
    pa, hit_a = render_points_cpu(g.means, g.rgb, c2w, ke, w, h)
    row["cpu_points_all_psnr_covered_db"] = ap.psnr(pa, gt_img, mask=hit_a) if hit_a.any() else None
    row["cpu_points_all_hit_pct"] = float(100.0 * hit_a.mean())
    both = hit_a & (alpha >= 0.5)
    row["gsplat_vs_cpu_points_db"] = ap.psnr(img, pa, mask=both) if both.any() else None
    row["gsplat_covered_on_point_hits_db"] = ap.psnr(img, gt_img, mask=both) if both.any() else None
    pc = (np.linalg.inv(cv.gl_c2w_to_cv_c2w(c2w))[:3, :3] @ g.means.T).T + np.linalg.inv(cv.gl_c2w_to_cv_c2w(c2w))[:3, 3]
    row["means_in_front_pct"] = float(100.0 * np.mean(pc[:, 2] > 0))
    po = None
    if f in mo.diag_points:
        P, C = mo.diag_points[f]
        po, hit_o = render_points_cpu(P, np.asarray(C, float) / 255.0, c2w, ke, w, h)
        row["cpu_points_own_psnr_covered_db"] = ap.psnr(po, gt_img, mask=hit_o) if hit_o.any() else None
        row["cpu_points_own_hit_pct"] = float(100.0 * hit_o.mean())
        row["gauss_own_nn_rel"] = gaussians_vs_points_nn(g.means, P, c2w)
    kr = k_vs_reference(sess, k_full, row.get("full_wh") or (w, h))
    if kr:
        row["k_vs_reference"] = kr
        row["k_ref_fx_ratio"], row["k_ref_fy_ratio"] = kr["fx_ratio"], kr["fy_ratio"]
    if diag_dir is None:
        return
    blank = np.zeros_like(gt_img)
    diff = np.clip(3.0 * np.abs(img - gt_img), 0, 1)
    grid = np.concatenate([np.concatenate([gt_img, img, diff], 1), np.concatenate([pa, blank if po is None else po, alpha[..., None].repeat(3, -1)], 1)], 0)
    diag_dir.mkdir(parents=True, exist_ok=True)
    out = diag_dir / f"diag_input_{f:06d}.jpg"
    for q in (85, 70, 50):
        Image.fromarray((np.clip(grid, 0, 1) * 255).round().astype(np.uint8)).save(out, quality=q)
        if dump_bytes[0] + out.stat().st_size <= DIAG_DUMP_MAX_BYTES:
            break
    if dump_bytes[0] + out.stat().st_size > DIAG_DUMP_MAX_BYTES:
        out.unlink()
        row["diag_picture"] = "dropped (2 MB budget)"
        return
    dump_bytes[0] += out.stat().st_size
    row["diag_picture"] = f"diag/{out.name} (top: GT | gsplat | 3x|diff|; bottom: all means as points | own-frame points | gsplat alpha)"


def gaussians_vs_points_nn(means: np.ndarray, P: np.ndarray, c2w, max_n: int = 20000) -> Optional[float]:
    """(A) median distance from the wrapper's own-frame points to the nearest Gaussian mean, over the median camera-to-point
    distance. Same frame: about half a voxel (0.25 %); Gaussians moved by another Sim3 than the cameras: tens of %."""
    from scipy.spatial import cKDTree

    if len(means) == 0 or len(P) == 0:
        return None
    P = np.asarray(P, float)[:: max(1, len(P) // max_n)]
    d, _ = cKDTree(np.asarray(means, float)).query(P, k=1)
    scale = float(np.median(np.linalg.norm(P - np.asarray(c2w)[:3, 3], axis=1)))
    return float(np.median(d) / max(scale, 1e-12))


def diag_verdict(san: dict, points_output: bool = True) -> tuple[str, str]:
    """Codes from the T-016b probes, '+'-joined when several hold (thresholds DIAG_*). Point probes only apply when the
    Gaussians were built from per-pixel points (spec.output == "points")."""
    if not points_output:
        return "NOT_APPLICABLE", "native Gaussians: point probes do not apply"
    own = san.get("cpu_points_own_psnr_covered_db")
    nn = san.get("gauss_own_nn_rel")
    mv_own, mv_all = san.get("multiview_own_psnr_db"), san.get("multiview_all_psnr_db")
    gs = san.get("input_view_psnr_covered_db")
    codes, notes = [], []
    if own is not None and own < DIAG_OWN_OK_DB:
        codes.append("B_INPUT_OR_MAPPING")
        notes.append(f"own-frame points vs GT {own:.1f} dB < {DIAG_OWN_OK_DB}: GT != model input, or K/pose mapping")
    if nn is not None and nn > DIAG_NN_REL:
        codes.append("A_FRAME_MISMATCH")
        notes.append(f"own-frame points are {100 * nn:.1f} % of the scene distance from the nearest Gaussian: Gaussians not in the cameras' frame")
    if mv_all is not None and mv_all < DIAG_MV_OK_DB:
        codes.append("E_MULTIVIEW")
        notes.append(f"this frame through all frames' raw points {mv_all:.1f} dB on its own model input (own points alone {mv_own}); "
                     f"cross-view median |dz|/z {san.get('cross_view_abs_rel_median')}, front>5 % {san.get('cross_view_front_5pct')}: ghost layers")
    agree, cpu_cov = san.get("render_vs_cpu_splat_db"), san.get("cpu_splat_covered_db")
    if agree is not None and agree < DIAG_RENDER_AGREE_DB and cpu_cov is not None and gs is not None and cpu_cov - gs >= DIAG_RENDER_WORSE_DB:
        codes.append("C_RENDERER")
        notes.append(f"render path disagrees with the independent CPU splatter ({agree:.1f} dB between them) and is worse against GT "
                     f"({gs:.1f} vs {cpu_cov:.1f} dB): viewmat / K / quats / SH handling")
    info = (f"own {own}, raw multi-view {mv_all}, splat covered {gs}, CPU splatter covered {cpu_cov}, render-vs-CPU {agree}, nn {nn}, "
            f"halved scales {san.get('psnr_scale_half_covered_db')}, v2 rule {san.get('input_view_psnr_alt_v2_db')}")
    if not codes:
        return "NO_HARNESS_FAULT", info
    notes.append(info)
    return "+".join(codes), "; ".join(notes)


def geometry_for(mo: MethodOutput, pose_align: Optional[dict], align_info: Optional[dict], gt, flags: list) -> dict:
    if gt is None:
        return {"aligned": False, "reason": "NO_GT", "note": "no ground truth for this region"}
    if align_info is None:  # T-011 C2: GT present but no GPS -> no session alignment (was AttributeError)
        return {"aligned": False, "reason": "NO_GPS", "note": "no GPS in the session -> no session alignment -> GEO not judgeable (not D)"}
    if not align_info.get("accepted"):
        if align_info.get("reason") == "NOT_IMPLEMENTED":
            return {"aligned": False, "reason": "NOT_IMPLEMENTED", "note": "neutral reference cloud not implemented -> GEO not judgeable (not D)"}
        # T-014a: keep the specific cause (NO_GROUND_PLANE, UP_TILT, CAM_HEIGHT, SCALE_*, GROUND_FITNESS_LOW, FEW_GROUND_POINTS,
        # GPS_PATH_MISMATCH, GEO_RANGE_ERROR) next to the umbrella reason the reports count
        why = align_info.get("reason") or ("GEO_RANGE_ERROR" if "GEO_RANGE_ERROR" in (align_info.get("flags") or []) else "UNKNOWN")
        return {"aligned": False, "reason": "ALIGN_FAILED", "align_status": align_info.get("status") or "ALIGN_FAILED", "align_reason": why,
                "align_reject_reasons": align_info.get("reject_reasons") or [why],
                "note": f"session alignment not accepted ({why}) -> GEO not judgeable (not D)"}
    if pose_align is None:
        return {"aligned": False, "reason": "NO_POSE_ALIGN", "note": "no pose alignment to the reference"}
    to_ref = gm.Sim3(pose_align["scale"], np.asarray(pose_align["R"]), np.asarray(pose_align["t"]))
    to_enu = gm.Sim3.from_dict(align_info["transform"]).compose(to_ref)
    g = mo.gaussians
    keep = g.opacity > 0.5
    P = to_enu.apply(g.means[keep])
    cams = to_enu.apply(mo.c2w[:, :3, 3])
    if len(P) == 0:
        return {"aligned": True, "reason": "EMPTY_MODEL", "note": "no opaque Gaussians"}
    if len(P) > 300_000:
        P = P[np.random.default_rng(0).choice(len(P), 300_000, replace=False)]
    n = gm.estimate_normals(P, 12)
    cam_h = float(np.median(cams[:, 2]))
    ground, facade = gm.select_eval_points(P, cams, n, cam_h)
    out = {"aligned": True, "align_dof": align_info["icp"]["dof"],
           "scale_observable": align_info["icp"]["observability"].get("scale_observable"),
           "horizontal_observable": align_info["icp"]["observability"].get("horizontal_observable"),
           "align_fitness": align_info["icp"]["fitness"], "align_inlier_rmse_m": align_info["icp"]["inlier_rmse_m"],
           "n_ground": int(ground.sum()), "n_facade": int(facade.sum()), "rmse_cut_m": 2.0,
           "align_status": align_info.get("status") or "ALIGNED", "align_reason": None, "align_plausibility": align_info.get("plausibility")}
    # R2: with an unobservable scale the metre values rest on the camera-height prior (1.45 m): usable to compare
    # methods against each other (same alignment), not as absolute accuracy, and never highlighted as best.
    # T-011 D12: a 6-DoF re-alignment with the scale fixed to the prior reports scale_observable=None (not False);
    # that is the same "scale from the prior" case and must not be read as absolute accuracy.
    if not bool(out["scale_observable"]) or align_info["icp"]["observability"].get("scale_fixed"):
        out["scale_observable"] = False
    if out["scale_observable"] is False:
        out["judgeable"] = "relative_only"
        out["judgeable_note"] = "스케일=사전값(카메라 높이), 상대 비교만"
        flags.append("GEO_RELATIVE_ONLY: scale from the camera-height prior, compare methods only (not absolute accuracy)")
    else:
        out["judgeable"] = "absolute"
    near = np.ones(len(P), bool)
    if ground.sum() >= 2000:
        d = gm.vertical_to_surface(P[ground], gt.ground)
        s = gm.summarize(d, taus=(0.25,))
        out.update({"ground_med_m": s["median_m"], "acc025_pct": s["acc_0.25_pct"], "rmse_m": s["rmse_m"], "p90_m": s["p90_m"],
                    "rmse_excluded_pct": s["rmse_excluded_pct"]})
    else:
        out["ground_med_m"] = None
        out["reason"] = "FEW_GROUND_POINTS"
        flags.append(f"GEO1_NOT_JUDGEABLE: {int(ground.sum())} ground candidates < 2000")
    out["facade_med_m"] = None
    out["facade_note"] = "building outlines not wired yet (Catastro / Lantmateriet footprints) -> GEO-2 pending"
    if not out["horizontal_observable"]:
        out["facade_note"] = "horizontal unobservable -> GEO-2 not judgeable"
    # all-class C2C (QA default point-to-plane), accuracy and completeness inside the reconstructed area
    c = gm.c2c(P[near], gt.points, taus=(0.10, 0.25), with_completeness=False)
    out["c2c_all"] = c
    box_lo, box_hi = cams.min(0) - 10.0, cams.max(0) + 10.0
    gt_in = gt.ground[np.all((gt.ground[:, :2] >= box_lo[:2]) & (gt.ground[:, :2] <= box_hi[:2]), axis=1)]
    out["completeness_pct"] = gm.completeness(gt_in, P, 0.25) if len(gt_in) else None
    # sensitivity 5.5-9: per-method ICP (shape-only error)
    try:
        res = gm.icp_point_to_plane(P, gt.points, gm.Sim3(), dof=7 if out["scale_observable"] else 6)
        pg = res.transform.apply(P[ground]) if ground.sum() else None
        out["per_method_icp"] = {"accepted": res.accepted,
                                 "ground_med_m": float(np.median(gm.vertical_to_surface(pg, gt.ground))) if pg is not None and len(pg) else None}
    except Exception as exc:  # noqa: BLE001
        out["per_method_icp"] = {"error": str(exc)}
    return out


def refine_source_problem(out_dir: Path, config: str, dur: int) -> Optional[str]:
    """T-017: why an X-REF run cannot start (source run missing / not OK / no per-frame points for lowop), else None."""
    source, _, init = parse_refine_config(config)
    rj = out_dir / f"{source}_C-img_{dur}s.json"
    if not rj.is_file():
        return f"source run {rj.name} not found (list {source} before X-REF in --methods)"
    st = json.loads(rj.read_text()).get("status")
    if st != "OK":
        return f"source run {rj.name} has status {st}"
    mout = out_dir / f"{source}_C-img_{dur}s" / "method_out"
    if init == "lowop" and not (mout / "frame_points.npz").is_file():
        return f"init lowop needs {source} per-frame points (frame_points.npz; run {source} with PW_FRAME_POINTS_MAX > 0)"
    return None


def refine_summary(ref: Optional[dict], config: str) -> dict:
    """Flat X-REF record for the result JSON / results.csv (``refine.*``); config fields even when the run failed."""
    source, steps, init = parse_refine_config(config)
    out = {"exploratory": True, "from": source, "steps": steps, "init": init,
           "note": "T-017 exploratory sweep; p0_eval B1 (3,000 steps) is unchanged"}
    if ref:
        pd = ref.get("pose_delta") or {}
        out.update({"loop_s": ref.get("loop_s"), "ms_per_step": ref.get("ms_per_step"), "loop_s_at_step": ref.get("loop_s_at_step"),
                    "n_gaussians_init": ref.get("n_gaussians_init"), "n_gaussians_final": ref.get("n_gaussians_final"),
                    "pose_delta_rot_rms_deg": pd.get("rot_rms_deg"), "pose_delta_trans_rms_rel": pd.get("trans_rms_rel_scene"),
                    "pose_delta": pd, "schedule": ref.get("schedule"), "init_info": ref.get("init_info"), "train_hw": ref.get("train_hw")})
    return out


def synthetic_oracle(results: list[dict]) -> Optional[dict]:
    """T-014a / QA D14 (4): rehearsal-only check of an *accepted* session alignment with the synthetic oracle method.

    SYN-GOOD is the ground-truth scene with small noise, so after a right alignment its ground median is centimetres.
    Above ORACLE_GROUND_MED_MAX_M the session alignment is wrong whatever its own checks said. Real data has no
    SYN-GOOD run, so this returns None there (the check cannot fire)."""
    vals = [(r["duration_s"], get(r, "geometry.ground_med_m")) for r in results
            if r.get("method") == "SYN-GOOD" and get(r, "geometry.aligned") and isinstance(get(r, "geometry.ground_med_m"), (int, float))]
    if not vals:
        return None
    worst = max(v for _, v in vals)
    if worst <= geo_align.ORACLE_GROUND_MED_MAX_M:
        return None
    return {"method": "SYN-GOOD", "ground_med_m": {str(d): v for d, v in vals}, "max_m": worst,
            "threshold_m": geo_align.ORACLE_GROUND_MED_MAX_M}


def blank_geometry(r: dict, oracle: dict) -> None:
    """Empty every geometry value of a run whose session alignment the oracle rejected (kept under geometry.withheld)."""
    g = r.get("geometry")
    if not isinstance(g, dict) or not g.get("aligned"):
        return
    r["geometry"] = {"aligned": False, "reason": "ALIGN_FAILED", "align_status": geo_align.ALIGN_IMPLAUSIBLE,
                     "align_reason": geo_align.ALIGN_IMPLAUSIBLE, "oracle": oracle,
                     "note": f"synthetic oracle: SYN-GOOD ground median {oracle['max_m']:.2f} m > {oracle['threshold_m']} m -> "
                             "session alignment implausible, geometry values withheld",
                     "withheld": {k: g.get(k) for k in ("ground_med_m", "acc025_pct", "completeness_pct", "judgeable")}}
    r.setdefault("flags", []).append(f"ALIGN_IMPLAUSIBLE: SYN-GOOD ground median {oracle['max_m']:.2f} m > {oracle['threshold_m']} m")


def session_alignment(sess: Session, ref_poses: dict, ref_points, gt, out_dir: Path) -> Optional[dict]:
    if gt is None or not sess.gps:
        return None
    if ref_points is None or len(ref_points) < 100:
        return {"accepted": False, "reason": "NOT_IMPLEMENTED", "note": "no neutral reference cloud (S: SfM sparse points; A: triangulation pending)"}
    ids = sorted(ref_poses)
    T = np.stack([ref_poses[i] for i in ids])
    t = np.array([sess.t[sess.frame_ids.index(i)] for i in ids])
    from contracts.validate import parse_utc

    t0 = parse_utc(sess.meta["time"]["start_utc"]).timestamp()
    try:
        info = geo_align.align_session(ref_points, T, t, t0, sess.gps, gt, sess.path_kind, sess.meta.get("method_code"))
    except gm.GeoRangeError as exc:
        info = {"accepted": False, "status": "ALIGN_FAILED", "reason": "GEO_RANGE_ERROR", "reject_reasons": ["GEO_RANGE_ERROR"],
                "error": str(exc), "flags": ["GEO_RANGE_ERROR"]}
    (out_dir / "session_alignment.json").write_text(json.dumps(info, indent=1, default=float))
    if info.get("transform"):
        from recon.eval.metrics.geometry import Sim3

        S = Sim3.from_dict(info["transform"])
        try:
            geo_align.overlay_png(out_dir / "alignment_topview.png", gt.points, S.apply(ref_points), S.apply(T[:, :3, 3]))
        except Exception as exc:  # noqa: BLE001 - the picture is a QA aid, never fatal
            info.setdefault("flags", []).append(f"overlay picture failed: {exc}")
    return info


def session_gt(gt_root: Optional[Path], sess: Session):
    """(ground truth or None, choice info). T-011: the preset <region>/ or the extra <region>-*/ area that holds the
    start point (D3), and never for an indoor session (D11: airborne LiDAR is no truth indoors)."""
    if not gt_root:
        return None, None
    if sess.meta.get("environment") == "indoor":
        return None, {"chosen": None, "reason": "INDOOR"}
    from contracts.validate import parse_utc

    t0 = parse_utc(sess.meta["time"]["start_utc"]).timestamp()
    return geo_align.load_gt_for_session(Path(gt_root), sess.region, sess.gps, t0)


def run_session(path: Path, a) -> list[dict]:
    sess = load_session(path, validate=not a.no_validate)
    info = sess.info()
    out_dir = Path(a.out) / sess.region / sess.session_id
    out_dir.mkdir(parents=True, exist_ok=True)
    if a.run_sfm and sess.path_kind == "S" and not any(k in sess.sfm for k in ("glomap",)):
        from recon.eval import sfm

        sfm.run_reference(sess, a)
        sess = load_session(path, validate=False)
    ref_name, ref_poses, ref_points, metric_ref = pose_reference(sess, a.ref)
    sigma_s = None
    if "glomap" in sess.sfm and "colmap" in sess.sfm:
        from recon.eval import sfm

        sigma_s = sfm.sigma_s(sess.sfm["glomap"], sess.sfm["colmap"])
    gt, gt_pick = session_gt(a.gt_root, sess)
    align_info = session_alignment(sess, ref_poses, ref_points, gt, out_dir) if gt is not None else None
    sfm_ref = None
    if ref_name and not metric_ref:
        r0 = next(v for k, v in sess.sfm.items() if f"sfm_{v.tool}_{v.tool_version}" == ref_name)
        sfm_ref = {"tool": r0.tool, "tool_version": r0.tool_version, **(r0.meta.get("stats") or {}),
                   "registered_pct": 100.0 * r0.meta.get("frames_registered", 0) / max(r0.meta.get("frames_input", 1), 1),
                   "sigma_s_pct": sigma_s}
    session_json = {"info": info, "validation": sess.validation, "reference": ref_name, "sfm_ref": sfm_ref,
                    "alignment": align_info, "gt": None if gt is None else gt.source, "gt_area": gt_pick, "splits": {}, "env": env_info()}
    results = []
    for dur in a.durations:
        if info["actual_duration_s"] + 0.5 < dur and not sess.manual:
            session_json["splits"][str(dur)] = {"skipped": f"session shorter than {dur} s"}
            continue
        sp = splits.make_split(sess.frame_ids, sess.t, sess.manual, dur)
        if sess.manual and len(sp.input_ids) + len(sp.heldout_ids) < int(dur / splits.GRID_S):
            session_json["splits"][str(dur)] = {"skipped": "not enough frames", **sp.as_dict()}
            continue
        session_json["splits"][str(dur)] = sp.as_dict()
        href = heldout_reference(sess, ref_name, ref_poses, metric_ref, sp, a)  # T-019: held-out reference poses (evaluation only)
        session_json["splits"][str(dur)]["heldout_reference"] = {"source": href["source"], **href["info"]}
        inp = stage_inputs(sess, sp, out_dir / f"_stage_{dur}s")
        for code in a.methods:
            spec = all_specs()[code]
            configs = [c for c in a.configs if c in spec.configs] or ["C-img"]
            if sess.path_kind == "S":
                configs = [c for c in configs if c != "C-pose"] or ["C-img"]
            if code == "X-REF":
                configs = list(a.refine_configs)  # T-017: one run per source x steps x init (exploratory)
            for config in configs:
                if code == "B2" and dur != 60 and not a.b2_all_durations:
                    continue
                r = new_result(info, code, config, dur)
                r.update({"n_input": len(sp.input_ids), "n_heldout": len(sp.heldout_ids), "input_cap_reduced": False,
                          "spec": spec.as_dict(), "sfm_ref": sfm_ref,
                          "params": {"appearance": ap.APPEARANCE_PARAMS, "pose": pm.POSE_PARAMS, "geometry": gm.GEOMETRY_PARAMS,
                                     "split": splits.SPLIT_PARAMS, "points_to_gaussians": POINTS_TO_GAUSSIANS_RULE}})
                run_dir = out_dir / f"{code}_{config}_{dur}s"
                prev = out_dir / f"{code}_{config}_{dur}s.json"
                if a.skip_existing and prev.is_file() and json.loads(prev.read_text()).get("status") in ("OK", "OOM", "EMPTY"):
                    results.append(json.loads(prev.read_text()))
                    continue
                if run_dir.exists():
                    shutil.rmtree(run_dir)
                mout = run_dir / "method_out"
                repeats = 3 if (info.get("scene") in REPEAT_SCENES and dur == 30 and spec.kind == "feedforward") else 1
                extra = []
                if config == "C-pose":
                    pj = run_dir / "poses_in.json"
                    run_dir.mkdir(parents=True, exist_ok=True)
                    pj.write_text(json.dumps({"c2w": {str(i): sess.device_T[sess.frame_ids.index(i)].tolist() for i in sp.input_ids},
                                              "intrinsics": {k: sess.intrinsics[k] for k in ("fx", "fy", "cx", "cy")}}))
                    extra += ["--poses-json", str(pj)]
                if code in ("B1", "B2") and a.baseline_steps:
                    extra += ["--steps", str(a.baseline_steps)]
                sfm_in = None  # SfM folder handed to the baseline as input (R1 leak check)
                if code == "B1":
                    init = out_dir / f"{a.b1_init}_C-img_{dur}s" / "method_out"
                    if a.b1_fixed_sfm:
                        sfm_in = next(iter(sess.sfm.values()), None)
                        if sfm_in is not None:
                            extra += ["--sfm-dir", str(sfm_in.folder)]
                    extra += ["--init-dir", str(init)]
                if code == "X-REF":
                    why = refine_source_problem(out_dir, config, dur)
                    if why:
                        r["status"] = "CRASH"
                        r["error"] = why
                        r["flags"].append("XREF_SOURCE_MISSING: " + why)
                        r["refine"] = refine_summary(None, config)
                        write_result(out_dir, r)
                        results.append(r)
                        print(f"{sess.session_id} {code} {config} {dur}s -> SKIPPED: {why}", flush=True)
                        continue
                    extra += ["--init-dir", str(out_dir / f"{parse_refine_config(config)[0]}_C-img_{dur}s" / "method_out")]
                if code == "B2":
                    sfm_in = sess.sfm.get("glomap") or next(iter(sess.sfm.values()), None)
                    if sfm_in is None:
                        r["status"] = "CRASH"
                        r["flags"].append("B2 needs a reference SfM folder")
                        results.append(r)
                        write_result(out_dir, r)
                        continue
                    extra += ["--sfm-dir", str(sfm_in.folder)]
                if sfm_in is not None:
                    try:
                        assert_not_eval_sfm(sfm_in)
                        assert_sfm_clean(sfm_in, sp)
                    except splits.LeakError as exc:
                        r["status"] = "CRASH"
                        r["error"] = str(exc)
                        r["flags"].append("LEAK_EVAL_SFM_AS_INPUT" if "LEAK_EVAL_SFM_AS_INPUT" in str(exc) else "LEAK_SFM_INCLUDES_HELDOUT")
                        write_result(out_dir, r)
                        results.append(r)
                        print(f"{sess.session_id} {code} {config} {dur}s -> REFUSED: {exc}", flush=True)
                        continue
                st = run_worker(code, spec, inp, mout, a, config, repeats, extra, truth_for(a, sess.session_id))
                r["status"] = st.get("status")
                r["env"] = st.get("env") or env_info()
                r["versions"] = st.get("versions")
                r["timing_s"] = st.get("timing_s")
                r["gpu_mem_peak_gib"] = st.get("gpu_mem_peak_gib")
                if st.get("error"):
                    r["error"] = st["error"]
                if code == "X-REF":
                    r["flags"].append("EXPLORATORY: T-017 'FF + short optimisation' sweep, not a p0_eval configuration (B1 unchanged)")
                if r["status"] == "OK":
                    mo = MethodOutput.load(mout)
                    if code == "X-REF":
                        r["refine"] = refine_summary(mo.extra.get("refine"), config)
                    r["size"] = {"n_gaussians": len(mo.gaussians), "ply_mib": file_mib(mout / "gaussians.ply"),
                                 "spz_mib": file_mib(mout / "splat.spz"), "spz_writer": (st.get("spz") or {}).get("writer")}
                    if len(mo.gaussians) < EMPTY_MIN_GAUSSIANS:
                        r["status"] = "EMPTY"
                        r["flags"].append(f"EMPTY: {len(mo.gaussians)} Gaussians < {EMPTY_MIN_GAUSSIANS}")
                    else:
                        evaluate(sess, sp, mo, ref_name, ref_poses, ref_points, metric_ref, r, run_dir, a, align_info, gt, heldout_ref=href)
                elif code == "X-REF":
                    r["refine"] = refine_summary(None, config)
                write_result(out_dir, r)
                results.append(r)
                app_ = r.get("appearance") or {}
                fmt = lambda v: "n/a" if v is None else f"{v:.2f}"  # noqa: E731
                print(f"{sess.session_id} {code} {config} {dur}s -> {r['status']}"
                      + (f"  PSNR {fmt(app_.get('psnr_db'))} dB ({app_.get('heldout_pose_primary')}, {app_.get('heldout_pose_status')}),"
                         f" interp {fmt(app_.get('interp_psnr_db'))} dB" if app_ else ""), flush=True)
        if not a.keep_stage:
            shutil.rmtree(out_dir / f"_stage_{dur}s", ignore_errors=True)
    oracle = synthetic_oracle(results)
    if oracle:
        session_json["alignment"] = {**(align_info or {}), "accepted": False, "status": geo_align.ALIGN_IMPLAUSIBLE,
                                     "reason": geo_align.ALIGN_IMPLAUSIBLE, "oracle": oracle}
        for r in results:
            blank_geometry(r, oracle)
            write_result(out_dir, r)
    (out_dir / "session.json").write_text(json.dumps(session_json, indent=1, default=float), encoding="utf-8")
    return results


def parse_args(argv=None):
    ap_ = argparse.ArgumentParser(prog="python -m recon.eval run", description=__doc__.split("\n\n")[0])
    ap_.add_argument("--sessions", required=True, type=Path, help="export root (<region>/<session>/) or one session folder")
    ap_.add_argument("--out", required=True, type=Path)
    ap_.add_argument("--methods", default=",".join(PHASE1), help=f"comma list; phase 1 = {PHASE1}, baselines = {BASELINES}, exploratory = {EXPLORE} (after its sources), "
                     "synthetic: SYN-GOOD,SYN-NOISY,SYN-PTS")
    ap_.add_argument("--configs", default="C-img,C-pose")
    ap_.add_argument("--durations", default="15,30,60")
    ap_.add_argument("--gt-root", type=Path, help="gt_lidar root holding <region>/clip/*_enu.laz (T-004)")
    ap_.add_argument("--ref", help="reference SfM tool to use (default glomap, then colmap)")
    ap_.add_argument("--run-sfm", action="store_true", help="run GLOMAP + COLMAP reference SfM if derived/sfm_glomap_* is missing")
    ap_.add_argument("--sfm-cross", default="incremental", choices=["incremental", "none"], help="cross tool for sigma_S")
    ap_.add_argument("--ttpo", default="off", choices=heldout.TTPO_MODES, help="off (default, HD-23) | full (leaky, sensitivity) | split")
    ap_.add_argument("--heldout-pose", default="interp",
                     help="T-018 diagnostics: comma list of interp|ref_sim3|ttpo (or all). The scored held-out pose is ALWAYS "
                          "interp (p0_eval 5.4-1); the others only add appearance.heldout_pose_diag columns")
    ap_.add_argument("--heldout-pose-primary", default=HELDOUT_PRIMARY_DEFAULT, choices=HELDOUT_PRIMARY_CHOICES,
                     help="T-019: placement of the held-out camera for the PRIMARY appearance values (default ref_sim3 = reference "
                          "pose through the input-frame Sim3); the other one is always reported beside it (interp_* / ref_sim3_*)")
    ap_.add_argument("--eval-register", default="auto", choices=["auto", "off"],
                     help="T-019 S path: register the held-out frames into the FIXED reference model (derived/sfm_eval_*, "
                          "evaluation only) when the reference leaves them out")
    ap_.add_argument("--renderer", default="auto", choices=["auto", "gsplat", "cpu"])
    ap_.add_argument("--device", default="cuda")
    ap_.add_argument("--no-lpips", dest="lpips", action="store_false")
    ap_.add_argument("--b1-init", default="FF-VG", help="method whose output initialises B1 (the selected model)")
    ap_.add_argument("--b1-fixed-sfm", action="store_true", help="SA10 sensitivity")
    ap_.add_argument("--b2-all-durations", action="store_true")
    ap_.add_argument("--baseline-steps", type=int, help="override B1/B2 optimisation steps (self-test only)")
    ap_.add_argument("--refine-from", default="FF-MA", help="T-017 X-REF (exploratory): source feed-forward codes, comma list")
    ap_.add_argument("--refine-steps", default="300,1000,3000", help="T-017 X-REF: optimisation steps, comma list")
    ap_.add_argument("--refine-init", default="fused", help=f"T-017 X-REF: initialisations, comma list of {REFINE_INITS}")
    ap_.add_argument("--weights", default="", help="CODE=hf_repo,... (e.g. FF-MA=facebook/map-anything-apache)")
    ap_.add_argument("--truth", type=Path, help="synthetic truth .npz, or a folder of <session_id>.npz (SYN-* methods)")
    ap_.add_argument("--timeout", type=int, help="override the per-method timeout (s)")
    ap_.add_argument("--save-renders", type=int, default=99, help="held-out render/GT PNG pairs kept per run (default all: QA re-measures PSNR from them)")
    ap_.add_argument("--keep-stage", action="store_true")
    ap_.add_argument("--skip-existing", action="store_true", help="keep finished runs (resume after a stop / spot eviction)")
    ap_.add_argument("--no-validate", action="store_true")
    a = ap_.parse_args(argv)
    a.methods = [m.strip() for m in a.methods.split(",") if m.strip()]
    a.configs = [c.strip() for c in a.configs.split(",") if c.strip()]
    a.durations = [int(d) for d in a.durations.split(",") if d.strip()]
    a.weights = dict(kv.split("=", 1) for kv in a.weights.split(",") if "=" in kv)
    try:
        from recon.eval.heldout_diag import parse_modes

        a.heldout_pose_modes = parse_modes(a.heldout_pose)
    except ValueError as exc:
        ap_.error(str(exc))
    unknown = [m for m in a.methods if m not in all_specs()]
    if unknown:
        ap_.error(f"unknown methods {unknown}")
    try:
        src = [x.strip() for x in a.refine_from.split(",") if x.strip()]
        a.refine_configs = expand_refine_configs(src, [int(x) for x in a.refine_steps.split(",") if x.strip()],
                                                 [x.strip() for x in a.refine_init.split(",") if x.strip()])
    except ValueError as exc:
        ap_.error(f"--refine-*: {exc}")
    if "X-REF" in a.methods:
        bad = [x for x in src if x not in all_specs() or all_specs()[x].kind != "feedforward"]
        if bad or not a.refine_configs:
            ap_.error(f"--refine-from: {bad or 'empty'} (feed-forward codes only)")
        late = [x for x in src if x in a.methods and a.methods.index(x) > a.methods.index("X-REF")]
        if late:
            ap_.error(f"--methods: X-REF must come after its sources {late}")
    return a


def main(argv=None) -> int:
    a = parse_args(argv)
    sessions = find_sessions(a.sessions)
    if not sessions:
        print(f"no sessions under {a.sessions}")
        return 2
    a.out.mkdir(parents=True, exist_ok=True)
    bad = 0
    for s in sessions:
        try:
            run_session(s, a)
        except Exception as exc:  # noqa: BLE001 - keep going with the next session
            bad += 1
            print(f"SESSION FAILED {s}: {type(exc).__name__}: {exc}", flush=True)
    p = write_csv(a.out)
    print(f"results: {p}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
