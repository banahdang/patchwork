"""L-012: the calculation after the session. The live run sees about 10 neighbouring frames at a time, and the small bends of its windows add up (9 degrees and 25 % of the scene on a film of
one minute, 2027-01-02). One call of the same model on frames spread over the WHOLE session does not drift, but it is limited in the number of frames. So:

1. **frame**: one call on up to ``per_call`` frames, evenly spread. It is the coordinate system of everything below.
2. **fill**: the other keyframes in calls of the same kind (evenly spread too, never neighbours only), each with ``shared`` frames of the first call. The same pixels of the shared frames give the
   Sim3 into the first call's world (``live.map.robust_points_sim3``); how badly the shared frames fit then says how steady the model is on these pictures, for nothing.
3. **settle**: all depth maps against each other at once: poses and a smooth correction of the depth of every frame (6 + 12 numbers each) so that surfaces seen by several frames coincide
   (projective point-to-plane, robust, held near step 2 where nothing else decides). This is a global fit, not one frame after the other: a place seen again at the end pulls too.
4. **judge**: how well the depth maps agree with each other (``harmony``: no truth needed), for the live poses and for the new ones. If the model is not steady on these pictures the live result stays,
   unless the new one is clearly more consistent. The choice and its reason are in the info.

The live run's state is only read: its map and digest stay what they are. Nothing here is a measured accuracy: two calls of a model can be wrong in the same way.

**Unit**: the model is trained to give metric scale (its paper calls the output metric; the upstream code has a ``metric_scaling_factor``), but from pictures alone that is an estimate, and every call makes its
own: on 2027-01-02 the first live window (3 frames) and the call on 60 frames disagreed by 37 % on one session and by 1 % on the other. ``metres_per_unit`` is the one of step 1, which saw the
whole place. It is an estimate until somebody measures a door."""

from __future__ import annotations

import time
from typing import Optional

import numpy as np
from scipy.linalg import cho_factor, cho_solve
from scipy.spatial.transform import Rotation

from contracts import conventions as cv
from live import clean as cl
from live.accuracy import STABLE, sample
from live.map import match_grid, robust_points_sim3
from live.window import WindowResult

SCHEMA = "live-final/0.1"
PER_CALL, SHARED = 60, 20
GRID = 60_000  # lattice points asked for per frame: every 2nd pixel of 518 x 392
MAX_FRAMES = 300  # more keyframes: an even sample
ACCEL = "prep+mask_gpu"  # the two speed switches that do not change the numbers or the memory
FINAL_INDEX = 800_000  # call numbers of their own
SHARED_LIMITS = {"rotation_deg": 2.0, "centre_pct_scene": 5.0}  # RMS over the shared frames: beyond it the model is not steady
BETTER = 0.10  # an unsteady result must be this much more consistent than the live one to be used all the same
KNOTS = (3, 4)  # step 3: rows and columns of the net on which the correction of a frame's depth is given (between them: linear)
SIGMA = {"rot_deg": 0.5, "centre": 0.01, "depth": 0.015}  # how far step 3 may move things without being asked to by the surfaces (centre: share of the scene)

LIVE_SIGMA = {"rot_deg": 1.5, "centre": 0.03, "depth": 0.02}  # the live poses are farther off


class FinalError(RuntimeError):
    pass


def lattice(grid: Optional[dict], frames, c2w: dict, s: float = 1.0) -> dict:
    """Lattice points of one call -> {frame: {"z", "conf", "cam"}}: as ``live.mesh.take``, but with the confidence and nothing left out."""
    out: dict = {}
    if grid is None or grid.get("hw") is None or not len(grid["pix"]):
        return out
    H, w = (int(x) for x in grid["hw"])
    v, u = np.divmod(grid["pix"], w)
    lat = []
    for x in (v, u):
        q = np.unique(x)
        lat.append((int(q[0]), max(1, int(np.gcd.reduce(np.diff(q)))) if len(q) > 1 else 1))
    (r0, rs), (c0, cs) = lat
    r0, c0 = r0 % rs, c0 % cs
    shape = (H - 1 - r0) // rs + 1, (w - 1 - c0) // cs + 1  # of the whole picture, also when its border has no point
    r, c = (v - r0) // rs, (u - c0) // cs
    for f in frames:
        m = np.flatnonzero(grid["frame"] == f)
        if len(m) < 200:
            continue
        T = np.linalg.inv(cv.gl_c2w_to_cv_c2w(c2w[f]))
        P = grid["points"][m] @ T[:3, :3].T + T[:3, 3]
        ok = (P[:, 2] > 0) & np.isfinite(P).all(1)
        if ok.sum() < 200:
            continue
        P, rr, cc, q = P[ok], r[m][ok], c[m][ok], grid["conf"][m][ok]
        x, y = P[:, 0] / P[:, 2], P[:, 1] / P[:, 2]
        if np.ptp(x) < 1e-6 or np.ptp(y) < 1e-6:
            continue
        (fx, cx), (fy, cy) = np.polyfit(x, cc, 1), np.polyfit(y, rr, 1)
        if fx <= 0 or fy <= 0:
            continue
        z, k = np.zeros(shape, np.float32), np.zeros(shape, np.float32)
        z[rr, cc], k[rr, cc] = s * P[:, 2], q
        out[int(f)] = {"z": z, "conf": cl.quantile_rank(k, z > 0), "cam": np.array([fx, fy, cx, cy], np.float32)}
    return out


def stack(depth: dict, c2w: dict) -> dict:
    """{frame: lattice}, {frame: pose} -> a set (``live.clean``)."""
    ids = [f for f in sorted(depth) if f in c2w]
    if not ids:
        raise FinalError("no depth maps: this method gives none")
    h, w = (max(depth[f]["z"].shape[i] for f in ids) for i in (0, 1))
    Z, C = np.zeros((len(ids), h, w), np.float32), np.zeros((len(ids), h, w), np.uint8)
    for i, f in enumerate(ids):
        a, b = depth[f]["z"].shape
        Z[i, :a, :b] = depth[f]["z"]
        C[i, :a, :b] = depth[f].get("conf", np.where(depth[f]["z"] > 0, 128, 0))
    return {"ids": np.array(ids), "z": Z, "conf": C, "cam": np.stack([depth[f]["cam"] for f in ids]).astype(float), "c2w": np.stack([c2w[f] for f in ids]).astype(float)}


# ====================================================================== 1 + 2: the calls
def plan(ids: list, per_call: int = PER_CALL, shared: int = SHARED) -> list:
    """[[frames of the first call], [(new frames, shared frames) of each further one]]."""
    first = sample(list(ids), per_call)
    rest = [f for f in ids if f not in set(first)]
    room = max(1, per_call - shared)
    m = -(-len(rest) // room)
    fills = []
    for j in range(m):
        o = first[(j * len(first) // max(1, m * shared)):]
        fills.append((rest[j::m], sample(o, min(shared, len(first)))))
    return [first, fills]


def _ask(caller, packets: list, index: int, grid: int, accel: str):
    """One call with the dense lattice; the caller's own settings are put back."""
    keep = caller.frame_grid_max, caller.frame_points_max, caller.accel
    caller.frame_grid_max, caller.frame_points_max, caller.accel = grid, 200 * len(packets), accel  # the scattered points are not used here
    try:
        return caller.call(packets, index)
    finally:
        caller.frame_grid_max, caller.frame_points_max = keep[:2]
        caller.accel = keep[2] if caller.accel == accel else caller.accel  # a switch that took the worker down stays off


def _into(win: dict, first: dict, shared: list, n_max: int = 60_000) -> tuple:
    """Sim3 of a fill call into the first call's world from the same pixels of the shared frames; (alignment, info, per-frame residuals)."""
    X, Y, F = match_grid(win["grid"], first["grid"], shared)
    if len(X) < 500:
        raise FinalError("a call shares too little with the first one")
    s = slice(None, None, max(1, len(X) // n_max))
    X, Y, F = X[s], Y[s], F[s]
    C = {f: first["c2w"][f][:3, 3] for f in shared}
    a, info = robust_points_sim3(X, Y, np.linalg.norm(Y - np.stack([C[int(f)] for f in F]), axis=1))
    T = a.apply_poses(np.stack([win["c2w"][f] for f in shared]))
    G = np.stack([first["c2w"][f] for f in shared])
    rot = np.degrees(np.linalg.norm(Rotation.from_matrix(np.einsum("nji,njk->nik", T[:, :3, :3], G[:, :3, :3])).as_rotvec(), axis=1))
    return a, info, [(int(f), float(r), float(c)) for f, r, c in zip(shared, rot, np.linalg.norm(T[:, :3, 3] - G[:, :3, 3], axis=1))]


def _by_frame(res) -> dict:
    g = res.grid
    out = {}
    if g is not None:
        o = np.argsort(g["frame"], kind="stable")
        fr = g["frame"][o]
        cut = np.flatnonzero(np.diff(fr)) + 1
        for i in np.split(o, cut):
            if len(i):
                out[int(g["frame"][i[0]])] = {k: g[k][i] for k in ("pix", "points", "conf")}
    return out


def calls(st, caller, per_call: int = PER_CALL, shared: int = SHARED, grid: int = GRID, tell=lambda x: None, left=lambda: np.inf, accel: str = ACCEL, given: Optional[dict] = None, check: bool = True) -> tuple:
    """Steps 1 and 2. ``check``: if the first call took all frames, one more on every second of them, only to see whether the model says the same again. ``given``: the first call, already made (``live.accuracy.compare(keep=...)``). -> (depth {frame}, poses {frame} in the first call's world, info). ``left()``: seconds that remain; no further fill call when one would not fit."""
    ids = sorted(st.glob_c2w)
    use = sample(ids, MAX_FRAMES)
    packets = {p.frame_id: p for p in st.keyframes}
    n, tries = per_call, []
    t0 = time.perf_counter()
    if given is not None and not (set(given["ids"]) <= set(use) and len(given["ids"]) >= min(len(use), per_call // 2)):
        given = None
    while True:
        first, fills = plan(use, n if given is None else len(given["ids"]), min(shared, max(3, n // 3)))
        if given is not None and first == list(given["ids"]):
            res = WindowResult(FINAL_INDEX, first, given["c2w"], {}, np.zeros((0, 3)), np.zeros((0, 3), np.uint8), np.zeros(0, np.int64), "OK", grid=given["grid"])
            tries.append({"n_frames": len(first), "status": "taken over from the comparison", "seconds": 0.0})
            break
        given = None
        res = _ask(caller, [packets[f] for f in first], FINAL_INDEX + len(tries), grid, accel)
        tries.append({"n_frames": len(first), "status": res.status, "seconds": round(time.perf_counter() - t0, 2)})
        if res.status != "OOM" or n <= 12:
            break
        n //= 2
        t0 = time.perf_counter()
    if res.status != "OK":
        raise FinalError(f"first call: {res.status}")
    if res.grid is None:
        raise FinalError("no depth maps: this method gives none")
    base = {"c2w": res.c2w, "grid": _by_frame(res)}
    depth, c2w = lattice(res.grid, first, res.c2w), dict(res.c2w)
    took, rows, failed = tries[-1]["seconds"], [], []
    if not fills and check and len(first) >= 10:
        fills = [([], first[::2])]
    tell(1.0 / (1 + len(fills)))
    for j, (new, sh) in enumerate(fills):
        t = time.perf_counter()
        if left() < 1.3 * took:
            failed += [{"call": j + 1, "why": "no time left", "frames": len(new)}]
            continue
        r = _ask(caller, [packets[f] for f in sorted(new + sh)], FINAL_INDEX + 100 + j, grid, accel)
        try:
            if r.status != "OK":
                raise FinalError(r.status)
            a, info, rr = _into({"c2w": r.c2w, "grid": _by_frame(r)}, base, sh)
        except (FinalError, ValueError, np.linalg.LinAlgError) as exc:
            failed.append({"call": j + 1, "why": str(exc)[:200], "frames": len(new)})
            continue
        if new:
            depth.update(lattice(r.grid, new, r.c2w, a.s))
            T = a.apply_poses(np.stack([r.c2w[f] for f in new]))
            c2w.update({f: x for f, x in zip(new, T)})
        rows += [(j + 1, *x) for x in rr]
        took = max(took, time.perf_counter() - t)
        tell((2.0 + j) / (1 + len(fills)))
    z = np.concatenate([v["z"][v["z"] > 0][::50] for v in depth.values()])
    scene = float(np.median(z)) if len(z) else 1.0
    info = {"n_keyframes": len(ids), "n_used": len(c2w), "per_call": n, "calls": 1 + len(fills), "failed": failed, "tries": tries, "scene_depth": scene, "shared": None}
    if rows:
        q = np.array([x[2:] for x in rows])
        info["shared"] = {"n": len(rows), "rotation_deg_rms": float(np.sqrt((q[:, 0] ** 2).mean())), "rotation_deg_max": float(q[:, 0].max()),
                          "centre_pct_scene_rms": 100 * float(np.sqrt((q[:, 1] ** 2).mean())) / scene,
                          "definition": "the same frame in two calls after the Sim3 between them: how far the model disagrees with itself"}
    return depth, c2w, info


# ====================================================================== 3: settle
def _normals(z: np.ndarray, cam) -> np.ndarray:
    """Camera-frame normals towards the camera out of the depth raster (NaN where a neighbour is missing or a step is near)."""
    X = cl.rays(cam, *z.shape) * z[..., None]
    X[z <= 0] = np.nan
    a, b = np.full(X.shape, np.nan), np.full(X.shape, np.nan)
    a[:, 1:-1], b[1:-1] = X[:, 2:] - X[:, :-2], X[2:] - X[:-2]
    n = np.cross(a, b)
    with np.errstate(invalid="ignore", divide="ignore"):
        n /= np.linalg.norm(n, axis=-1, keepdims=True)
        n *= -np.sign((n * X).sum(-1, keepdims=True))
    return n


def settle(d: dict, rounds: int = 14, n_pts: int = 500, most: int = 16, sigma: dict = SIGMA, left=lambda: np.inf, tell=lambda x: None) -> tuple:
    """Step 3 on a set -> (set with new ``c2w`` and ``z``, info)."""
    n, (h, w) = len(d["ids"]), d["z"].shape[1:]
    if n < 2:
        return d, {"rounds": 0}
    step = max(1, int(round((h * w / 12_000) ** 0.5)))  # about 12 000 cells per frame are enough to look things up
    Z = np.stack([ndimage_median(z)[step // 2::step, step // 2::step] for z in d["z"]])
    cam = d["cam"].astype(float).copy()
    cam[:, :2] /= step
    cam[:, 2:] = (cam[:, 2:] - step // 2) / step
    hh, ww = Z.shape[1:]
    for i in range(n):
        Z[i][cl.edges(Z[i], 0.12, 0.25)] = 0
    N = np.stack([_normals(Z[i], cam[i]) for i in range(n)])
    scene = float(np.median(Z[Z > 0]))
    T = cl.cv_poses(d["c2w"])
    R, t = T[:, :3, :3].copy(), T[:, :3, 3].copy()
    K = KNOTS[0] * KNOTS[1]
    M = 6 + K
    g = np.zeros((n, K))  # depth factor of every frame: 1 + net
    U = _net(np.linspace(0, 1, hh), np.linspace(0, 1, ww))  # (cells, K)
    rng = np.random.default_rng(0)
    pick = []
    for i in range(n):
        k = np.flatnonzero((Z[i] > 0) & np.isfinite(N[i]).all(-1))
        pick.append(np.sort(rng.choice(k, min(n_pts, len(k)), replace=False)) if len(k) else k)
    rays = [cl.rays(cam[i], hh, ww).reshape(-1, 3) for i in range(n)]
    sg = np.r_[[np.radians(sigma["rot_deg"])] * 3, [sigma["centre"] * scene] * 3, [sigma["depth"]] * K]
    R0, t0 = R.copy(), t.copy()
    who, hist, done = None, [], 0
    lim = np.geomspace(0.10, 0.02, max(2, rounds - 3))
    for it in range(rounds):
        Zi = Z * (1 + g @ U.T).reshape(Z.shape)
        if it % 4 == 0:
            G = np.tile(np.eye(4), (n, 1, 1))
            G[:, :3, :3], G[:, :3, 3] = R, t
            who = cl.partners({"ids": d["ids"], "z": Zi.astype(np.float32), "cam": cam, "c2w": np.stack([cv.cv_c2w_to_gl_c2w(x) for x in G])}, most)
        tol = lim[min(it, len(lim) - 1)]
        H, B = np.zeros((M * n, M * n)), np.zeros(M * n)
        res = []
        for i in range(n):
            k = pick[i]
            a = (rays[i][k] * Zi[i].ravel()[k][:, None]) @ R[i].T  # from the camera's centre
            X = a + t[i]
            ni = N[i].reshape(-1, 3)[k] @ R[i].T
            ui = U[k]
            for j in who[i]:
                Y = (X - t[j]) @ R[j]
                with np.errstate(divide="ignore", invalid="ignore"):
                    q = np.stack([cam[j, 0] * Y[:, 0] / Y[:, 2] + cam[j, 2], cam[j, 1] * Y[:, 1] / Y[:, 2] + cam[j, 3]], 1)
                e = np.flatnonzero((Y[:, 2] > 1e-6) & (q > -0.5).all(1) & (q[:, 0] < ww - 0.5) & (q[:, 1] < hh - 0.5))
                if len(e) < 20:
                    continue
                m = np.rint(q[e, 1]).astype(int) * ww + np.rint(q[e, 0]).astype(int)
                dj, nj = Zi[j].ravel()[m], N[j].reshape(-1, 3)[m]
                ok = (dj > 0) & np.isfinite(nj).all(1) & (np.abs(dj - Y[e, 2]) < 2.5 * tol * dj)
                e, m, dj, nj = e[ok], m[ok], dj[ok], nj[ok] @ R[j].T
                ok = (nj * ni[e]).sum(1) > 0.7
                e, m, dj, nj = e[ok], m[ok], dj[ok], nj[ok]
                if len(e) < 20:
                    continue
                b = (rays[j][m] * dj[:, None]) @ R[j].T
                rr = (nj * (X[e] - b - t[j])).sum(1)
                s = 0.01 * dj
                x = rr / (tol * dj)
                wt = np.where(np.abs(x) < 1, (1 - x ** 2) ** 2, 0.0) / s ** 2  # Tukey
                res.append(np.abs(rr / dj))
                na, nb = (nj * a[e]).sum(1), (nj * b).sum(1)
                Ji = np.concatenate([np.cross(a[e], nj), nj, na[:, None] * ui[e]], 1)
                Jj = -np.concatenate([np.cross(b, nj), nj, nb[:, None] * U[m]], 1)
                # neighbouring points of a depth map err together: count a pair as about 20 independent measurements
                wt *= min(1.0, 20.0 / len(e))
                A, C = slice(M * i, M * i + M), slice(M * j, M * j + M)
                Wi, Wj = Ji * wt[:, None], Jj * wt[:, None]
                H[A, A] += Ji.T @ Wi
                H[C, C] += Jj.T @ Wj
                x = Wi.T @ Jj
                H[A, C] += x
                H[C, A] += x.T
                B[A] -= Wi.T @ rr
                B[C] -= Wj.T @ rr
        off = np.concatenate([Rotation.from_matrix(np.einsum("nij,nkj->nik", R, R0)).as_rotvec(), t - t0, g], 1)
        H[np.diag_indices(M * n)] += np.tile(1 / sg ** 2, n)
        B -= (off / sg ** 2).ravel()
        x = cho_solve(cho_factor(H), B).reshape(n, M)
        R = np.einsum("nij,njk->nik", Rotation.from_rotvec(x[:, :3]).as_matrix(), R)
        t, g = t + x[:, 3:6], g + x[:, 6:]
        hist.append(float(np.median(np.concatenate(res))) if res else None)
        done = it + 1
        tell(done / rounds)
        if left() < 0 or (it > len(lim) and np.abs(x / sg).max() < 0.02):
            break
    out = {**d, "z": d["z"].copy()}
    U = _net(((np.arange(h) - step // 2) / step / max(1, hh - 1)).clip(0, 1), ((np.arange(w) - step // 2) / step / max(1, ww - 1)).clip(0, 1))
    G = np.tile(np.eye(4), (n, 1, 1))
    G[:, :3, :3], G[:, :3, 3] = R, t
    for i in range(n):
        out["z"][i] *= (1 + U @ g[i]).reshape(h, w).astype(np.float32)
    out["c2w"] = np.stack([cv.cv_c2w_to_gl_c2w(x) for x in G])
    ang = np.degrees(np.linalg.norm(off[:, :3], axis=1))
    return out, {"rounds": done, "gap_pct_of_depth": [None if v is None else round(100 * v, 3) for v in hist], "moved_deg_median": float(np.median(ang)), "moved_deg_max": float(ang.max()),
                 "depth_changed_pct_rms": 100 * float(np.sqrt(((g - g.mean(0)) ** 2).mean())), "moved_pct_scene_median": 100 * float(np.median(np.linalg.norm(off[:, 3:6], axis=1))) / scene, "pairs": int(sum(map(len, who)))}


def _net(r: np.ndarray, c: np.ndarray) -> np.ndarray:
    """(len(r) * len(c), knots) weights of the ``KNOTS`` at rows ``r`` and columns ``c`` (both 0..1)."""
    hat = lambda x, n: np.maximum(0, 1 - np.abs(x[:, None] * (n - 1) - np.arange(n)))  # noqa: E731
    return np.einsum("ra,cb->rcab", hat(r, KNOTS[0]), hat(c, KNOTS[1])).reshape(len(r) * len(c), -1)


def ndimage_median(z: np.ndarray) -> np.ndarray:
    from scipy import ndimage

    return np.where(z > 0, ndimage.median_filter(z, 3), 0).astype(np.float32)


# ====================================================================== 4: judge
def harmony(d: dict, tol: float = 0.03, n_pts: int = 400) -> dict:
    """How well the depth maps of a set agree, without a truth: points of every frame looked up in all others. ``score`` = agree / (agree + looked through); looked through = the other
    picture saw something more than ``tol`` farther away where the point should be. Two copies of a wall behind each other count against it from one of their sides."""
    T, n = cl.cv_poses(d["c2w"]), len(d["ids"])
    step = max(1, int(round((d["z"].shape[1] * d["z"].shape[2] / 12_000) ** 0.5)))
    Z, cam = d["z"][:, ::step, ::step], d["cam"] / step
    nf = []
    for i in range(n):
        z = np.where(cl.edges(Z[i], 0.12, 0.25), 0, Z[i])
        nf.append((z, *cl.near_far(z)))
    P, own = [], []
    for i in range(n):
        k = np.flatnonzero(nf[i][0])
        k = k[np.linspace(0, len(k) - 1, min(n_pts, len(k))).astype(int)] if len(k) else k
        m = np.zeros(Z[i].size, bool)
        m[k] = True
        P.append(cl.world(nf[i][0], cam[i], T[i], m.reshape(Z[i].shape)))
        own.append(np.full(len(k), i))
    P, own = np.concatenate(P).astype(np.float32), np.concatenate(own)
    A, B = np.zeros((n, n)), np.zeros((n, n))
    for j in range(n):
        i, q, r, c = cl.look(P, nf[j][0], cam[j], T[j])
        _, lo, hi, full = nf[j]
        lo, hi, full = lo[r, c], hi[r, c], full[r, c]
        other = own[i] != j
        a = other & (lo > 0) & (lo <= q * (1 + tol)) & (hi >= q * (1 - tol))
        b = other & full & (lo > q * (1 + tol))
        A[:, j], B[:, j] = np.bincount(own[i[a]], minlength=n), np.bincount(own[i[b]], minlength=n)
    each = (A.sum(0) + A.sum(1)) / np.maximum(1, A.sum(0) + A.sum(1) + B.sum(0) + B.sum(1))
    return {"score": float(A.sum() / max(1.0, A.sum() + B.sum())), "per_frame": each, "n_agree": int(A.sum()), "n_through": int(B.sum())}


def _to_live(d: dict, live: dict) -> tuple:
    """Moves a set into the live map's world (Sim3 of the camera centres, rotation from the cameras) so that the page's view, the refined segments and the new map lie on each other."""
    from recon.eval.metrics.pose import align, align_given_rotation, chordal_rotation

    k = [i for i, f in enumerate(d["ids"]) if int(f) in live]
    A, B = d["c2w"][k], np.stack([live[int(d["ids"][i])] for i in k])
    R = chordal_rotation(A[:, :3, :3], B[:, :3, :3])
    s, t = align_given_rotation(A[:, :3, 3], B[:, :3, 3], R, True)
    if not np.isfinite(s) or s <= 0:
        a = align(A, B, "sim3")
        s, R, t = a.s, a.R, a.t
    T = d["c2w"].copy()
    T[:, :3, :3], T[:, :3, 3] = R @ T[:, :3, :3], s * T[:, :3, 3] @ R.T + t
    return {**d, "c2w": T, "z": (d["z"] * s).astype(np.float32)}, float(s)


def _settled_live(live: dict, left, tell) -> tuple:
    out, info = settle(live, left=left, tell=lambda x: tell("settle", x), sigma=LIVE_SIGMA)
    return out, harmony(out)["score"], info


def run(st, caller, per_call: int = PER_CALL, shared: int = SHARED, limit_s: float = 0.0, tell=lambda step, x: None, reference_stable: Optional[bool] = None, grid: int = GRID, given: Optional[dict] = None) -> tuple:
    """-> (set: depth, confidence, cameras, ``c2w`` and ``c2w_live`` in the live map's world, ``metres_per_unit`` or None; info). ``tell(step, 0..1)``: progress. ``FinalError``: nothing to work with.
    A ``caller`` with ``got`` = what ``calls`` gave before is not asked again (``live.final_check``)."""
    t0 = time.perf_counter()
    left = (lambda: limit_s - (time.perf_counter() - t0)) if limit_s else (lambda: np.inf)
    info: dict = {"schema": SCHEMA, "status": "OK", "seconds": {}}

    def lap(name):
        now = time.perf_counter() - t0
        info["seconds"][name] = round(now - sum(info["seconds"].values()), 2)

    live_depth = {f: v for f, v in st.depth.items() if f in st.glob_c2w}
    live = stack(live_depth, st.glob_c2w) if live_depth else None
    new = None
    try:
        depth, c2w, info["calls"] = caller.got if hasattr(caller, "got") else calls(st, caller, per_call, shared, grid, lambda x: tell("calls", x), left, given=given, check=reference_stable is None)
        lap("calls")
        new = stack(depth, c2w)
    except FinalError as exc:
        info["calls"] = {"error": str(exc)}
        if live is None:
            raise
    if new is not None:
        sh = info["calls"]["shared"]
        steady = None if sh is None else sh["rotation_deg_rms"] <= SHARED_LIMITS["rotation_deg"] and sh["centre_pct_scene_rms"] <= SHARED_LIMITS["centre_pct_scene"]
        info["steady"] = False if reference_stable is False or steady is False else True if steady or reference_stable else None
        info["steady_from"] = {"shared_frames": steady, "compare": reference_stable, "limits": {**SHARED_LIMITS, "compare": STABLE}}
        before = harmony(new)
        settled, info["settle"] = settle(new, left=left, tell=lambda x: tell("settle", x))
        after = harmony(settled)
        info["harmony"] = {"calls": before["score"], "settled": after["score"]}
        if after["score"] >= before["score"] - 0.005:
            new, best = settled, after
        else:
            best, info["settle"]["used"] = before, False
        lap("settle")
        med = float(np.median(best["per_frame"]))
        bad = best["per_frame"] < 0.5 * med  # a camera that was flipped or put somewhere else
        info["frames_left_out"] = [int(f) for f in new["ids"][bad]]
        new = take(new, ~bad)
    old = harmony(live)["score"] if live is not None else None
    if live is not None:
        info.setdefault("harmony", {})["live"] = old
    kept = None
    if new is None:
        use, why = "live", "the calculation after the session failed"
    elif old is None:
        use, why = "final", "there is no live depth to compare with"
    elif info["steady"] is False and best["score"] < max(old + BETTER, (kept := _settled_live(live, left, tell))[1]):
        use, why = "live", "the model is not steady on these pictures, and its result is not clearly more consistent than the live one"
    elif best["score"] < old - 0.02:
        use, why = "live", "the live poses fit the depth maps better"
    else:
        use, why = "final", "its depth maps agree better with each other" if best["score"] > old else "as consistent as the live result and without its drift"
    info.update(used=use, why=why)
    if use == "live":
        out, h, info["settle_live"] = kept or _settled_live(live, left, tell)
        info["harmony"]["live_settled"] = h
        out = out if h >= old else live
        metres = None
    else:
        out, s = _to_live(new, st.glob_c2w)
        metres = 1.0 / s
    out["c2w_live"] = np.stack([st.glob_c2w[int(f)] for f in out["ids"]])
    out["metres_per_unit"] = metres
    info["metres_per_unit"] = metres
    info["unit"] = "estimated by the model from the pictures, not measured" if metres else "not known: the live map's own unit"
    info["n_frames"] = len(out["ids"])
    lap("judge")
    info["total_s"] = round(time.perf_counter() - t0, 2)
    return out, info


def live_only(st) -> dict:
    """The live run's own depth and poses as a set, for a material without the calculation after the session."""
    d = stack({f: v for f, v in st.depth.items() if f in st.glob_c2w}, st.glob_c2w)
    return {**d, "c2w_live": d["c2w"], "metres_per_unit": None}


def take(d: dict, k) -> dict:
    """Some frames of a set."""
    n = len(d["ids"])
    return {a: (v[k] if isinstance(v, np.ndarray) and v.ndim and len(v) == n else v) for a, v in d.items()}


def points(d: dict, conf_min: float = 0.0, voxel: Optional[float] = None, rgb: Optional[np.ndarray] = None, most: int = 400_000, step: int = 2) -> dict:
    """The point map of a cleaned set: one point per cube (mean), colours from ``rgb`` (n, h, w, 3), ``n_views`` = frames in the cube, ``conf`` = 0..1 as in the live map (half views, half how
    many other frames agreed)."""
    from live.map import GlobalMap

    T = cl.cv_poses(d["c2w"])
    z0 = d["z"][d["z"] > 0]
    if not len(z0):
        raise FinalError("nothing is left of the depth maps")
    m = GlobalMap(voxel or 0.008 * float(np.median(z0[::97])), most)
    A, s = d.get("agree"), d.get("vote_step", 1)
    for i, z in enumerate(d["z"]):
        k = np.zeros(z.shape, bool)
        k[::step, ::step] = True
        k &= z > 0
        if not k.any():
            continue
        r, c = np.nonzero(k)
        a = np.ones(len(r)) if A is None else np.minimum(A[i][np.minimum(r // s, A.shape[1] - 1), np.minimum(c // s, A.shape[2] - 1)] / 3.0, 1.0).clip(0.05)
        m.integrate(cl.world(z, d["cam"][i], T[i], k), rgb[i][k] if rgb is not None else np.full((len(r), 3), 128, np.uint8), np.full(len(r), int(d["ids"][i])), a, i)
    ex = m.export()
    k = ex["conf"] >= conf_min
    return {a: v[k] for a, v in ex.items()}
