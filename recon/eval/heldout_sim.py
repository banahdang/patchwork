"""T-018: how far is the midpoint held-out pose off on a P0 capture (walking, 2 fps), and what does that cost in PSNR?

    python -m recon.eval.heldout_sim --out <dir> [--n-traj 300] [--n-render 12] [--image <real frame>] [--dl3dv-transforms <json>]

Synthetic walking trajectories (no measurement): forward speed 1.0-1.4 m/s (0.5-0.7 m between 2 fps frames), slow
heading changes, gait (vertical bob at the step frequency 1.7-2.1 Hz, lateral sway and body yaw at half of it), hand
jitter and deliberate look-around of the phone (Ornstein-Uhlenbeck processes). Three scenarios (steady / typical /
loose) bracket the operator. Frames are taken at 2 fps, held-out k mod 8 == 4 (30 s: 7 frames), pose = SLERP/linear
midpoint of k-1, k+1 (p0_eval 5.4-1), exactly like the harness.

Outputs (in --out): heldout_sim.json, heldout_sim_frames.csv, heldout_sim.png.

* pose error of the midpoint rule: rotation (deg), translation (cm);
* expected on-screen shift at 512 x 288 (iPhone main camera, 16:9 video, horizontal FOV ~69 deg): median image
  displacement of scene points 3-30 m in front;
* PSNR of a PERFECT model rendered at the midpoint pose against the same model at the true pose (synthetic scene,
  CPU splatter): the ceiling the primary held-out score can reach on that trajectory;
* optional ``--image``: PSNR of a real frame against itself shifted by 1..32 px (texture-dependent shift -> PSNR curve);
* optional ``--dl3dv-transforms``: the same midpoint error measured on a real hand-held trajectory (nerfstudio
  transforms.json) at several frame spacings (every 1, 2, 4, 6 registered frames).
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Optional

import numpy as np
from scipy.spatial.transform import Rotation

from recon.eval import heldout, splits

FPS = 2.0
DURATION_S = 30.0
DT = 0.01
EVAL_W, EVAL_H = 512, 288
HFOV_DEG = 69.0
F_EVAL = (EVAL_W / 2) / np.tan(np.radians(HFOV_DEG / 2))
SCENARIOS = {
    # turn: heading-rate OU sigma (deg/s, tau 2 s); look: phone yaw/pitch relative to the walking direction as a smooth
    # look-around (OU on the angular RATE, sigma deg/s, tau look_tau s, leaky integration 5 s); jitter: hand shake OU sigma
    # (deg) per axis, tau 0.3 s; gait: body yaw / pitch / roll amplitudes (deg); bob / sway (m)
    "steady": {"turn": 3.0, "look": 4.0, "look_tau": 1.0, "jitter": 0.15, "gait_deg": (0.3, 0.2, 0.3), "bob": 0.015, "sway": 0.015},
    "typical": {"turn": 6.0, "look": 10.0, "look_tau": 0.8, "jitter": 0.3, "gait_deg": (0.6, 0.4, 0.6), "bob": 0.02, "sway": 0.025},
    "loose": {"turn": 10.0, "look": 20.0, "look_tau": 0.6, "jitter": 0.6, "gait_deg": (1.0, 0.7, 1.0), "bob": 0.03, "sway": 0.035},
}
CAM_HEIGHT = 1.45
SIM_PARAMS = {"fps": FPS, "duration_s": DURATION_S, "speed_mps": [1.0, 1.4], "step_hz": [1.7, 2.1], "eval_wh": [EVAL_W, EVAL_H],
              "hfov_deg": HFOV_DEG, "f_eval_px": float(F_EVAL), "scenarios": SCENARIOS, "depths_m": [3.0, 30.0],
              "holdout": "k mod 8 == 4, midpoint of k-1, k+1 (p0_eval 4.2-3, 5.4-1)"}


def _ou(n: int, sigma: float, tau: float, rng) -> np.ndarray:
    """Stationary Ornstein-Uhlenbeck samples at DT spacing (std = sigma)."""
    a = np.exp(-DT / tau)
    x = np.empty(n)
    x[0] = rng.normal(0, sigma)
    e = rng.normal(0, sigma * np.sqrt(1 - a * a), n)
    for i in range(1, n):
        x[i] = a * x[i - 1] + e[i]
    return x


def _smooth_look(n: int, sigma_rate: float, tau: float, rng, leak_s: float = 5.0) -> np.ndarray:
    """Smooth look-around angle (deg): OU angular rate, leaky integration (no unbounded drift)."""
    r = _ou(n, sigma_rate, tau, rng)
    x = np.empty(n)
    x[0] = 0.0
    a = 1 - DT / leak_s
    for i in range(1, n):
        x[i] = a * x[i - 1] + r[i] * DT
    return x


def walk(scenario: str, rng, duration_s: float = DURATION_S, look_offset_deg: float = 0.0):
    """One trajectory sampled at 2 fps: (t (n,), c2w (n,4,4)) in a y-up world (x east, z south), canonical camera."""
    p = SCENARIOS[scenario]
    n = int(round(duration_s / DT)) + 1
    t = np.arange(n) * DT
    v0, fs = rng.uniform(1.0, 1.4), rng.uniform(1.7, 2.1)
    ph = rng.uniform(0, 2 * np.pi, 4)
    v = v0 * (1 + 0.05 * np.sin(2 * np.pi * fs * t + ph[0]))
    psi = np.radians(rng.uniform(0, 360)) + np.cumsum(np.radians(_ou(n, p["turn"], 2.0, rng))) * DT
    fwd = np.stack([np.cos(psi), np.sin(psi)], 1)
    left = np.stack([-np.sin(psi), np.cos(psi)], 1)
    xy = np.cumsum(v[:, None] * fwd, 0) * DT
    xy += left * (p["sway"] * np.sin(np.pi * fs * t + ph[1]))[:, None]
    z = CAM_HEIGHT + p["bob"] * np.sin(2 * np.pi * fs * t + ph[2])
    gy, gp, gr = p["gait_deg"]
    yaw = np.degrees(psi) + look_offset_deg + _smooth_look(n, p["look"], p["look_tau"], rng) + gy * np.sin(np.pi * fs * t + ph[3]) + _ou(n, p["jitter"], 0.3, rng)
    pitch = -5.0 + 0.5 * _smooth_look(n, p["look"], p["look_tau"], rng) + gp * np.sin(2 * np.pi * fs * t + ph[2]) + _ou(n, p["jitter"], 0.3, rng)
    roll = gr * np.sin(np.pi * fs * t + ph[1]) + _ou(n, p["jitter"], 0.3, rng)
    step = int(round(1.0 / (FPS * DT)))
    idx = np.arange(0, n, step)[: int(duration_s * FPS)]
    from recon.eval.synth_scene import look_at_c2w

    M = np.array([[1, 0, 0], [0, 0, 1], [0, -1, 0]], float)  # ENU (x east, y north, z up) -> y-up world
    T = np.zeros((len(idx), 4, 4))
    for j, i in enumerate(idx):
        yw, pt = np.radians(yaw[i]), np.radians(pitch[i])
        pos = M @ np.array([xy[i, 0], xy[i, 1], z[i]])
        f = M @ np.array([np.cos(pt) * np.cos(yw), np.cos(pt) * np.sin(yw), np.sin(pt)])
        T[j] = look_at_c2w(pos, pos + f)
        T[j, :3, :3] = T[j, :3, :3] @ Rotation.from_euler("z", roll[i], degrees=True).as_matrix()
    return t[idx], T


def midpoint_errors(T: np.ndarray) -> list[dict]:
    out = []
    for k in range(len(T)):
        if not splits.is_heldout(k) or k + 1 >= len(T):
            continue
        Tm = heldout.interpolate_pose(T[k - 1], T[k + 1], 0.5)
        dr = float(np.degrees(Rotation.from_matrix(Tm[:3, :3].T @ T[k][:3, :3]).magnitude()))
        out.append({"k": k, "rot_deg": dr, "trans_cm": 100 * float(np.linalg.norm(Tm[:3, 3] - T[k][:3, 3])),
                    "step_m": float(np.linalg.norm(T[k][:3, 3] - T[k - 1][:3, 3])), "T_mid": Tm, "T_true": T[k]})
    return out


def shift_px(T_true: np.ndarray, T_mid: np.ndarray, rng, n: int = 4000) -> float:
    """Median displacement at 512 x 288 of points 3-30 m (log-uniform) inside the true view."""
    from recon.eval.heldout_diag import project

    k = {"fx": F_EVAL, "fy": F_EVAL, "cx": EVAL_W / 2, "cy": EVAL_H / 2}
    u, v = rng.uniform(0, EVAL_W, n), rng.uniform(0, EVAL_H, n)
    d = np.exp(rng.uniform(np.log(3.0), np.log(30.0), n))
    pc = np.stack([(u - k["cx"]) / k["fx"] * d, (v - k["cy"]) / k["fy"] * d, d], 1)  # OpenCV camera
    from contracts import conventions as cv

    C = cv.gl_c2w_to_cv_c2w(T_true)
    P = (C[:3, :3] @ pc.T).T + C[:3, 3]
    uv, z = project(P, T_mid, k)
    ok = z > 0
    return float(np.median(np.linalg.norm(uv[ok] - np.stack([u, v], 1)[ok], axis=1)))


def scene_psnr(pairs: list, seed: int = 7) -> list[float]:
    """Perfect model: synthetic scene rendered at the midpoint vs at the true pose (scene placed around the walk)."""
    from recon.eval import synth_scene
    from recon.eval.metrics import appearance as ap
    from recon.eval.render import render_cpu

    P, C, _ = synth_scene.make_scene(seed, density=60.0)
    g = synth_scene.scene_gaussians(P, C)
    g.log_scales[:] = np.log(0.05)
    k = {"fx": F_EVAL, "fy": F_EVAL, "cx": EVAL_W / 2, "cy": EVAL_H / 2}
    out = []
    for T_true, T_mid in pairs:
        a, _ = render_cpu(g, T_true, k, EVAL_W, EVAL_H)
        b, _ = render_cpu(g, T_mid, k, EVAL_W, EVAL_H)
        out.append(ap.psnr(b, np.round(a * 255) / 255))
    return out


def placed_in_scene(T_true: np.ndarray, T_mid: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Move a held-out pose pair (same rigid motion for both) to look at the synthetic building from ~8 m."""
    from recon.eval import synth_scene

    anchor = synth_scene.look_at_c2w(np.array([5.0, CAM_HEIGHT, 3.0]), np.array([7.0, 2.0, -8.0]))
    D = anchor @ np.linalg.inv(_level(T_true))
    return D @ T_true, D @ T_mid


def _level(T: np.ndarray) -> np.ndarray:
    """Yaw-only frame of a camera (keeps the pitch/roll and the error between the pair)."""
    f = -T[:3, 2]
    yaw = np.arctan2(f[0], -f[2])
    L = np.eye(4)
    L[:3, :3] = Rotation.from_euler("y", -yaw).as_matrix()
    L[:3, 3] = T[:3, 3]
    return L


def image_shift_curve(path: Path, shifts=(1, 2, 4, 8, 16, 32)) -> dict:
    from PIL import Image

    from recon.eval.heldout_diag import _psnr

    im = Image.open(path).convert("RGB")
    s = EVAL_W / max(im.size)
    if s < 1:
        im = im.resize((round(im.size[0] * s), round(im.size[1] * s)), Image.BOX)
    a = np.asarray(im, float) / 255.0
    m = max(shifts)
    g = a[m:-m, m:-m]
    return {str(dx): _psnr(a[m:-m, m - dx:a.shape[1] - m - dx], g) for dx in shifts}


def dl3dv_spacing(path: Path, strides=(1, 2, 4, 6)) -> dict:
    j = json.loads(Path(path).read_text())
    fr = sorted(j["frames"], key=lambda f: f["file_path"])
    T = np.array([f["transform_matrix"] for f in fr], float)
    f512 = j["fl_x"] * EVAL_W / max(j["w"], j["h"])
    out = {"n_registered": len(T), "f_eval_px": f512}
    for s in strides:
        e = midpoint_errors(T[::s])
        r = np.array([x["rot_deg"] for x in e])
        out[f"every_{s}"] = {"n": len(r), "rot_deg_median": float(np.median(r)), "rot_deg_p90": float(np.percentile(r, 90)),
                             "rot_px_median_dl3dv_fov": float(np.median(r) * np.pi / 180 * f512),
                             "rot_px_median_iphone_fov": float(np.median(r) * np.pi / 180 * F_EVAL)}
    return out


def pct(x, q) -> float:
    return float(np.percentile(np.asarray(x, float), q))


def main(argv=None) -> int:
    ap_ = argparse.ArgumentParser(prog="python -m recon.eval.heldout_sim", description=__doc__.split("\n\n")[0])
    ap_.add_argument("--out", type=Path, required=True)
    ap_.add_argument("--n-traj", type=int, default=300, help="trajectories per scenario (pose statistics)")
    ap_.add_argument("--n-render", type=int, default=12, help="held-out frames per scenario rendered for the PSNR ceiling")
    ap_.add_argument("--image", type=Path, help="a real frame for the shift -> PSNR curve")
    ap_.add_argument("--dl3dv-transforms", type=Path, help="nerfstudio transforms.json of a DL3DV scene")
    ap_.add_argument("--seed", type=int, default=0)
    a = ap_.parse_args(argv)
    a.out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(a.seed)
    res = {"params": SIM_PARAMS, "scenarios": {}, "note": "SYNTHETIC trajectories: an estimate, not a measurement"}
    rows = []
    for sc in SCENARIOS:
        errs = []
        for i in range(a.n_traj):
            _, T = walk(sc, rng)
            for e in midpoint_errors(T):
                e["shift_px"] = shift_px(e["T_true"], e["T_mid"], rng)
                e["traj"] = i
                errs.append(e)
        pick = rng.choice(len(errs), min(a.n_render, len(errs)), replace=False)
        ps = scene_psnr([placed_in_scene(errs[j]["T_true"], errs[j]["T_mid"]) for j in pick]) if a.n_render > 0 else []
        for j, p in zip(pick, ps):
            errs[j]["psnr_perfect_model_db"] = p
        rot = [e["rot_deg"] for e in errs]
        tr = [e["trans_cm"] for e in errs]
        sh = [e["shift_px"] for e in errs]
        res["scenarios"][sc] = {
            "n_frames": len(errs), "step_m_median": float(np.median([e["step_m"] for e in errs])),
            "rot_deg": {"p50": pct(rot, 50), "p90": pct(rot, 90), "max": float(np.max(rot))},
            "trans_cm": {"p50": pct(tr, 50), "p90": pct(tr, 90)},
            "shift_px": {"p50": pct(sh, 50), "p90": pct(sh, 90)},
            "share_shift_ge_2px": float(np.mean(np.asarray(sh) >= 2)), "share_shift_ge_4px": float(np.mean(np.asarray(sh) >= 4)),
            "psnr_perfect_model_db": {"n": len(ps), "p50": pct(ps, 50) if ps else None, "p10": pct(ps, 10) if ps else None,
                                      "p90": pct(ps, 90) if ps else None},
        }
        rows += [{"scenario": sc, **{k: v for k, v in e.items() if not k.startswith("T_")}} for e in errs]
    if a.image:
        res["real_image_shift_curve_db"] = image_shift_curve(a.image)
    if a.dl3dv_transforms:
        res["dl3dv_trajectory"] = dl3dv_spacing(a.dl3dv_transforms)
    (a.out / "heldout_sim.json").write_text(json.dumps(res, indent=1, default=float), encoding="utf-8")
    keys = ["scenario", "traj", "k", "rot_deg", "trans_cm", "step_m", "shift_px", "psnr_perfect_model_db"]
    with open(a.out / "heldout_sim_frames.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    _plot(res, rows, a.out / "heldout_sim.png")
    for sc, v in res["scenarios"].items():
        print(f"{sc:8s} rot p50 {v['rot_deg']['p50']:.2f} p90 {v['rot_deg']['p90']:.2f} deg | trans p50 {v['trans_cm']['p50']:.1f} cm | "
              f"shift p50 {v['shift_px']['p50']:.1f} p90 {v['shift_px']['p90']:.1f} px | perfect-model PSNR p50 "
              f"{v['psnr_perfect_model_db']['p50'] if v['psnr_perfect_model_db']['p50'] is not None else float('nan'):.1f} dB")
    return 0


def _plot(res: dict, rows: list, path: Path) -> Optional[Path]:
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:
        return None
    fig, ax = plt.subplots(1, 2, figsize=(10, 3.6))
    cols = {"steady": "#4C78A8", "typical": "#F58518", "loose": "#54A24B"}
    bins = np.linspace(0, 40, 41)
    for sc in res["scenarios"]:
        sh = [r["shift_px"] for r in rows if r["scenario"] == sc]
        ax[0].hist(np.clip(sh, 0, 40), bins=bins, histtype="step", lw=1.8, color=cols.get(sc), label=sc)
    ax[0].set_xlabel("midpoint held-out pose: image shift at 512 px (px, median of points 3-30 m)")
    ax[0].set_ylabel("held-out frames")
    ax[0].legend(frameon=False)
    curve = res.get("real_image_shift_curve_db")
    if curve:
        xs = [int(k) for k in curve]
        ax[1].plot(xs, [curve[k] for k in curve], "o-", color="#333333", label="real frame shifted by x px")
    pr = [(r["shift_px"], r["psnr_perfect_model_db"]) for r in rows if r.get("psnr_perfect_model_db") is not None]
    if pr:
        ax[1].scatter([p[0] for p in pr], [p[1] for p in pr], s=14, color="#F58518", label="perfect model at midpoint pose (synthetic)")
    ax[1].set_xscale("log", base=2)
    ax[1].set_xlabel("image shift (px)")
    ax[1].set_ylabel("PSNR (dB)")
    ax[1].legend(frameon=False, fontsize=8)
    for a_ in ax:
        a_.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    plt.close(fig)
    return path


if __name__ == "__main__":
    raise SystemExit(main())
