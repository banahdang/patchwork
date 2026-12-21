"""Two user controls -> one concrete settings bundle.

* **sensitivity** (감도, 0..1): how much evidence a frame / point needs to be accepted.
  Higher = more permissive (more keyframes, lower point-confidence threshold, wider
  multi-view tolerance, fewer required observations) -> more points pass.
* **degree** (정도, 0..1): how much work / detail the reconstruction gets.
  Higher = longer windows, finer voxels, larger map budget, higher model input resolution (L-003),
  (placeholders) richer representation, more refinement steps.

Everything a run used is written to the result JSON (``Settings.as_dict``).
Fields marked ``applied=False`` in ``PLACEHOLDERS`` are recorded but have no effect in L0.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field


def lerp(a: float, b: float, s: float) -> float:
    return float(a + (b - a) * s)


def _clip01(x: float) -> float:
    x = float(x)
    if not 0.0 <= x <= 1.0:
        raise ValueError(f"control value must be in [0, 1], got {x}")
    return x


@dataclass(frozen=True)
class KeyframeSettings:
    min_dt_s: float  # never two keyframes closer than this (virtual time)
    max_dt_s: float  # always take a keyframe after this gap
    trans_m: float  # device-pose path: camera move (metres, device poses are metric) that triggers a keyframe
    rot_deg: float  # device-pose path: rotation that triggers a keyframe
    img_diff: float  # image path: mean abs difference of 32x24 grey thumbnails (0..1)


@dataclass(frozen=True)
class MapSettings:
    conf_min: float  # points with confidence below this are not exported / shown by default
    consistency_tol_pct: float  # multi-view agreement tolerance, % of depth
    min_views: int  # exported points need at least this many distinct frames
    voxel_frac: float  # voxel = voxel_frac x median camera-point distance of the first window
    max_points: int  # memory cap (voxels)
    overflow: str = "coarsen"  # coarsen | evict_low_conf
    align: str = "centres+depth"  # window -> global Sim3: centres | centres+depth | points (live.map.align_window)


@dataclass(frozen=True)
class WindowSettings:
    window: int  # keyframes per call (N)
    stride: int  # new keyframes between calls (S)
    frame_points_max: int  # PW_FRAME_POINTS_MAX handed to the wrapper per call (= per-frame budget x window)
    warm_start: int = 0  # L-002: first call at this many keyframes (2..window), then grow by stride to window; 0 = off
    late_policy: str = "wait"  # L-002: wait (queue every window) | drop (skip stale frames / keyframes when behind)
    late_frame_s: float = 1.0  # drop: a frame that arrives more than this after its capture time is discarded
    input_long_side: int = 0  # L-003: model input long side (px, multiple of 14); 0 = the wrapper's own size (518 for FF-MA)


@dataclass(frozen=True)
class Settings:
    sensitivity: float
    degree: float
    preset: str
    keyframes: KeyframeSettings
    map: MapSettings
    window: WindowSettings
    placeholders: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)


PRESETS = {
    "preview": {"sensitivity": 0.7, "degree": 0.1},
    "balanced": {"sensitivity": 0.5, "degree": 0.5},
    "precise": {"sensitivity": 0.3, "degree": 0.9},
}


def settings(sensitivity: float = 0.5, degree: float = 0.5, preset: str = "custom", window: int | None = None,
             stride: int | None = None, overflow: str = "coarsen", max_points: int | None = None,
             align: str = "centres+depth", warm_start: int = 0, late_policy: str = "wait", late_frame_s: float = 1.0,
             input_long_side: int | None = None) -> Settings:
    s, d = _clip01(sensitivity), _clip01(degree)
    kf = KeyframeSettings(
        min_dt_s=lerp(0.75, 0.125, s),
        max_dt_s=lerp(3.0, 1.0, s),
        trans_m=lerp(0.50, 0.05, s),
        rot_deg=lerp(15.0, 2.0, s),
        img_diff=lerp(0.10, 0.01, s),
    )
    n = int(window) if window else int(round(lerp(4, 16, d)))
    st = int(stride) if stride else max(1, n // 2)
    if n < 2 or not 1 <= st < n:
        raise ValueError(f"need window >= 2 and 1 <= stride < window (got {n}, {st})")
    mp = MapSettings(
        conf_min=lerp(0.80, 0.10, s),
        consistency_tol_pct=lerp(0.5, 5.0, s),
        min_views=int(round(lerp(3, 1, s))),
        voxel_frac=lerp(0.02, 0.005, d),
        max_points=int(max_points) if max_points else int(round(lerp(50_000, 400_000, d))),
        overflow=overflow,
        align=align,
    )
    if mp.overflow not in ("coarsen", "evict_low_conf"):
        raise ValueError(f"overflow must be coarsen or evict_low_conf, got {overflow}")
    ws_ = int(warm_start or 0)
    if ws_ and not 2 <= ws_ <= n:
        raise ValueError(f"warm_start must be 0 (off) or 2..window (got {ws_}, window {n})")
    if late_policy not in ("wait", "drop"):
        raise ValueError(f"late_policy must be wait or drop, got {late_policy}")
    if late_frame_s <= 0:
        raise ValueError("late_frame_s must be > 0")
    # L-003: 336..518 px (a hypothesis until the GPU grid measures it): 518 is the size MapAnything was trained at, so the
    # low end stays at 65 % of it instead of the 252 px of the L0 placeholder
    side = int(round(lerp(336, 518, d) / 14)) * 14 if input_long_side is None else int(input_long_side)
    if side and (side % 14 or not 112 <= side <= 1036):
        raise ValueError(f"input_long_side must be 0 (wrapper default) or a multiple of 14 in 112..1036, got {side}")
    ws = WindowSettings(window=n, stride=st, frame_points_max=int(round(lerp(2_500, 20_000, d))) * n, warm_start=ws_,
                        late_policy=late_policy, late_frame_s=float(late_frame_s), input_long_side=side)
    ph = {
        "representation": {"value": "points" if d < 0.5 else ("points+gaussians" if d < 0.85 else "gaussians"), "applied": False,
                           "note": "L3 (incremental splats)"},
        "refine_steps": {"value": int(round(lerp(0, 2000, d))), "applied": False, "note": "L3 (short gsplat refinement)"},
    }
    return Settings(s, d, preset, kf, mp, ws, ph)


def from_preset(name: str, **kw) -> Settings:
    if name not in PRESETS:
        raise KeyError(f"unknown preset {name}; known: {sorted(PRESETS)}")
    p = dict(PRESETS[name])
    p.update({k: v for k, v in kw.items() if k in ("sensitivity", "degree") and v is not None})
    rest = {k: v for k, v in kw.items() if k not in ("sensitivity", "degree")}
    return settings(p["sensitivity"], p["degree"], preset=name, **rest)
