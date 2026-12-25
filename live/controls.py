"""Two user controls -> one concrete settings bundle.

* **sensitivity** (감도, 0..1): how much evidence a frame / point needs to be accepted.
  Higher = more permissive (more keyframes, lower point-confidence threshold, wider
  multi-view tolerance, fewer required observations) -> more points pass.
* **degree** (정도, 0..1): how much work / detail the reconstruction gets.
  Higher = longer windows, finer voxels, larger map budget (model input resolution: only 504 -> 518 px, L-004),
  (placeholders) richer representation, more refinement steps.

Everything a run used is written to the result JSON (``Settings.as_dict``).
Fields marked ``applied=False`` in ``PLACEHOLDERS`` are recorded but have no effect in L0.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace

from recon.eval.accel_names import canonical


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
    align: str = "centres+depth"  # window -> global Sim3: one of live.map.ALIGN_MODES (live.map.align_window)


@dataclass(frozen=True)
class WindowSettings:
    window: int  # keyframes per call (N)
    stride: int  # new keyframes between calls (S)
    frame_points_max: int  # PW_FRAME_POINTS_MAX handed to the wrapper per call (= per-frame budget x window)
    warm_start: int = 0  # L-002: first call at this many keyframes (2..window), then grow by stride to window; 0 = off
    late_policy: str = "wait"  # L-002: wait (queue every window) | drop (skip stale frames / keyframes when behind)
    late_frame_s: float = 1.0  # drop: a frame that arrives more than this after its capture time is discarded
    anchors: int = 0  # L-005: of the N frames, this many are much older keyframes that see the same place (live.anchors); 0 = off
    input_long_side: int = 0  # L-003: model input long side (px, multiple of 14); 0 = the wrapper's own size (518 for FF-MA)
    preview: int = 0  # L-008: frames of the quick preview call between two windows (live.preview); 0 = off
    preview_anchors: int = 2  # of these, the newest keyframes of the map (the preview is aligned on them)
    preview_every: int = 1  # preview when this many keyframes have not been shown yet
    preview_first: int = 0  # L-009: a preview of the first keyframes (so many) before the first window; 0 = off
    start_fast: bool = False  # L-009: until the first map a keyframe every min_dt_s, also when the picture hardly changes
    accel: str = ""  # L-008: speed switches the wrapper is asked for (recon.eval.methods.accel), "" = none; what ran is in the result ("accel")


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


# L-004, from the L-003 GPU measurements (MapAnything, L40S, one outdoor scene; README section 3). Every preset runs the model at
# the wrapper's own input size (0 = 518 px for FF-MA): 420 px doubled the trajectory error and 336 px was worse.
#   preview   = 10/2 + fast (user decision 2026-12-23), L-008 GPU: server share 0.60 s (newest frame) / 0.73 s (all keyframes), load 0.56,
#               error 1.07 x that of 10/5 without switches, which was the default before (--window 10 --stride 5 --accel off)
#   balanced  = 15/7 with the keyframe spacing it was measured at (sensitivity 0.3 -> about 1 s between keyframes; at 0.5 the
#               keyframes come twice as fast and the load would be about 0.9: estimate). Measured at 504 px, not at 518 px.
#   precise   = 20/9, not measured
PRESETS = {
    "preview": {"sensitivity": 0.5, "degree": 0.5, "window": 10, "stride": 2, "input_long_side": 0},
    "balanced": {"sensitivity": 0.3, "degree": 0.5, "window": 15, "stride": 7, "input_long_side": 0},
    "precise": {"sensitivity": 0.3, "degree": 0.9, "window": 20, "stride": 9, "input_long_side": 0},
}

DEFAULT_ACCEL = "fast"  # prep + mask_gpu + direct: same result as without on the GPU (L-008, 3 scenes); "off" = none
DEFAULT_PRESET = "preview"  # user decision 2026-12-22: new scenery within seconds (T1) first, T2 adds the quality behind it
PRESET_ALIASES = {"default": "preview", "fast": "preview"}  # "preview" is a full setting, not a trial run: clearer names for the same


def settings(sensitivity: float = 0.5, degree: float = 0.5, preset: str = "custom", window: int | None = None,
             stride: int | None = None, overflow: str = "coarsen", max_points: int | None = None,
             align: str = "centres+depth", warm_start: int = 0, late_policy: str = "wait", late_frame_s: float = 1.0,
             input_long_side: int | None = None, anchors: int = 0, preview: int = 0, preview_anchors: int = 2, preview_every: int = 1,
             accel: str | None = None, kf_interval_s: float = 0.0, preview_first: int = 0, start_fast: bool = False) -> Settings:
    """``accel``: None = ``DEFAULT_ACCEL``, "" or "off" = the plain wrapper. ``kf_interval_s`` (L-008): a keyframe every so many seconds whatever the picture shows (the pace of the phone test, 0.5)."""
    s, d = _clip01(sensitivity), _clip01(degree)
    kf = KeyframeSettings(
        min_dt_s=lerp(0.75, 0.125, s),
        max_dt_s=lerp(3.0, 1.0, s),
        trans_m=lerp(0.50, 0.05, s),
        rot_deg=lerp(15.0, 2.0, s),
        img_diff=lerp(0.10, 0.01, s),
    )
    if kf_interval_s:
        if not 0.05 <= kf_interval_s <= 10:
            raise ValueError(f"kf_interval_s must be 0 (off) or 0.05..10 s, got {kf_interval_s}")
        kf = replace(kf, min_dt_s=0.9 * kf_interval_s, max_dt_s=0.9 * kf_interval_s)  # 0.9: capture times are not exact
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
    an = int(anchors or 0)
    if an and not 1 <= an < n - st:
        raise ValueError(f"anchors must leave at least one recent shared keyframe: 0 <= anchors < window - stride (got {an}, {n}, {st})")
    # L-004: 504..518 px only. Measured on the GPU (L-003, plaza, window 10/5): 518 px ATE 0.37 % / ARE 0.9 deg, 420 px 0.75 % / 5.5 deg,
    # 336 px 1.06 % / 10 deg, so the control never goes lower by itself; an explicit --input-long-side still can
    side = int(round(lerp(504, 518, d) / 14)) * 14 if input_long_side is None else int(input_long_side)
    if side and (side % 14 or not 112 <= side <= 1036):
        raise ValueError(f"input_long_side must be 0 (wrapper default) or a multiple of 14 in 112..1036, got {side}")
    pv, pa, pe = int(preview or 0), int(preview_anchors), int(preview_every)
    if pv and not (1 <= pa < pv <= n and pe >= 1):
        raise ValueError(f"preview needs 1 <= preview_anchors < preview <= window and preview_every >= 1 (got {pa}, {pv}, {n}, {pe})")
    pf = int(preview_first or 0) if pv else 0
    if pf and not 2 <= pf <= pv:
        raise ValueError(f"preview_first must be 0 (off) or 2..preview (got {pf}, {pv})")
    accel = canonical("" if accel == "off" else DEFAULT_ACCEL if accel is None else accel)
    ws = WindowSettings(window=n, stride=st, frame_points_max=int(round(lerp(2_500, 20_000, d))) * n, warm_start=ws_,
                        late_policy=late_policy, late_frame_s=float(late_frame_s), anchors=an, input_long_side=side,
                        preview=pv, preview_anchors=pa, preview_every=pe, accel=accel, preview_first=pf, start_fast=bool(start_fast))
    ph = {
        "representation": {"value": "points" if d < 0.5 else ("points+gaussians" if d < 0.85 else "gaussians"), "applied": False,
                           "note": "L3 (incremental splats)"},
        "refine_steps": {"value": int(round(lerp(0, 2000, d))), "applied": False, "note": "L3 (short gsplat refinement)"},
    }
    return Settings(s, d, preset, kf, mp, ws, ph)


def from_preset(name: str, **kw) -> Settings:
    name = PRESET_ALIASES.get(name, name)
    if name not in PRESETS:
        raise KeyError(f"unknown preset {name}; known: {sorted(PRESETS)}")
    p = dict(PRESETS[name])
    p.update({k: v for k, v in kw.items() if k in ("sensitivity", "degree") and v is not None})
    rest = {k: v for k, v in kw.items() if k not in ("sensitivity", "degree")}
    # the preset's window / stride apply unless the caller sets one of them or another degree (then: the degree rule)
    if kw.get("degree") is None and not kw.get("window") and not kw.get("stride"):
        rest.update(window=p["window"], stride=p["stride"])
    if rest.get("input_long_side") is None:
        rest["input_long_side"] = p["input_long_side"]
    return settings(p["sensitivity"], p["degree"], preset=name, **rest)
