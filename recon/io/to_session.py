"""One memo line -> one standard session folder (contract 1.1.0, ADR 0001 5.1-5.3).

Two phases per line:

1. ``plan_line``: read metadata only (ffprobe, zip manifest, GPX), compute the
   UTC window and ``clock_sync``, run the time/position cross-checks. Risky
   findings stop the line here, before any frame is decoded, unless the user
   passes ``--accept-warnings``.
2. ``build_session``: in a staging folder next to the sessions root, copy the
   originals to ``raw/``, decode frames **in memory**, blur faces and plates,
   write only the blurred frames, write the contract files and
   ``raw/raw_manifest.json`` + ``privacy/blur_report.json``, run
   ``contracts/validate.py`` and only then move the folder into
   ``sessions/{region}/{session_id}/`` (rename = atomic on one volume).

Conventions and the validator come from ``contracts/`` (no copies here).
"""

from __future__ import annotations

import csv
import io
import json
import re
import shutil
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
from PIL import Image

from recon.io import areas as areasmod
from recon.io import gpx as gpxmod
from recon.io import nerfcapture_loader as ncl
from recon.io import raw_manifest as rawman
from recon.io import spike_loader as spl
from recon.io import video_loader as vl
from recon.io.common import (
    BENIGN_VALIDATOR_WARNINGS,
    CONVERTER_NAME,
    CONVERTER_VERSION,
    REGIONS,
    SCHEMA_VERSION,
    ConversionError,
    Findings,
    cv,
    fmt_num,
    local_tz_offset_s,
    parse_utc,
    region_timezone,
    tz_location_mismatch,
    sha256_file,
    tool_version,
    utc_iso,
    validate_session,
    write_json,
)
from recon.io.registry import consent_for, device_info
from recon.privacy.blur import FrameBlurrer, session_orientations

SESSION_DIR_RE = re.compile(r"^(?P<date>[0-9]{8})_(?P<device>[a-z0-9][a-z0-9-]{1,23})_(?P<seq>[0-9]{3})$")
POSES_HEADER = "frame_id,t_device,tx,ty,tz,qx,qy,qz,qw"
UUID_NS = uuid.NAMESPACE_URL
MEMO_START_TOL_MIN = 20.0
CLOCK_RMS_RISK_S = 1.5


@dataclass
class Options:
    extract_fps: float = 2.0
    video_time_anchor: str = "start"  # "start" | "end" (CR-14 of T-001: confirm on the first field day)
    video_pose_source: str = "sfm"  # ADR 0001 5.3 (D1-V -> sfm); "none" if no SfM is planned
    jpeg_quality: int = 95
    accept_warnings: bool = False
    allow: frozenset = frozenset()  # risk codes released by their own option (common.HARD_RISKS): --allow-area-far etc.
    areas: dict | None = None  # area registry {(region, area): AreaEntry}; None = recon/io/areas.json only


@dataclass
class LineContext:
    day_dir: Path
    day_date: str
    device_token: str
    line_no: int
    fields: dict
    gpx: list = field(default_factory=list)  # list[GpxData]

    @property
    def source(self) -> Path:
        return self.day_dir / self.fields["file"]

    @property
    def label(self) -> str:
        return f"{self.day_dir.name}/{self.fields.get('file', '?')}"


@dataclass
class SessionPlan:
    ctx: LineContext
    kind: str  # "video" | "nerfcapture" | "spike"
    source_sha256: str
    region_id: str
    area_id: str | None
    tz: str
    device: dict
    contributor: dict
    consent: dict
    start_u: float = 0.0
    end_u: float = 0.0
    clock_sync: dict = field(default_factory=dict)
    gps_points: list = field(default_factory=list)
    findings: Findings = field(default_factory=Findings)
    session_id: str | None = None
    preferred_id: str | None = None
    probe: object = None
    rotation_check: dict | None = None
    nc: object = None
    nc_clock: dict | None = None
    spike: object = None
    evidence: dict = field(default_factory=dict)

    @property
    def date(self) -> str:
        return datetime.fromtimestamp(self.start_u, ZoneInfo("UTC")).strftime("%Y%m%d")


# --------------------------------------------------------------------------
# Phase 1: plan
# --------------------------------------------------------------------------


def detect_kind(path: Path) -> str:
    suf = path.suffix.lower()
    if suf in vl.VIDEO_SUFFIXES:
        return "video"
    if suf == ".zip":
        try:
            with zipfile.ZipFile(path) as zf:
                if ncl.is_nerfcapture_zip(zf):
                    return "nerfcapture"
                if spl.is_spike_zip(zf):
                    return "spike"
        except zipfile.BadZipFile as exc:
            raise ConversionError("E_ZIP", f"{path.name}: not a zip file ({exc})") from exc
        raise ConversionError("E_KIND", f"{path.name}: zip is neither a NeRFCapture dataset nor a WebXR spike export (Spectacular Rec etc. not supported yet)")
    raise ConversionError("E_KIND", f"{path.name}: unsupported capture file type")


def _region_and_tz(fields: dict, findings: Findings) -> tuple[str, str | None, str]:
    region = fields["region"]
    if region not in REGIONS:
        raise ConversionError("E_REGION", f"region={region} unknown")
    reg_tz = region_timezone(region)
    memo_tz = fields.get("tz")
    if reg_tz and memo_tz and memo_tz != reg_tz:
        findings.risk("R_TZ_REGION", f"tz={memo_tz} but {region} is {reg_tz} in contracts/regions.json")
    tz = memo_tz or reg_tz
    if not tz:
        raise ConversionError("E_TZ", f"region={region} needs tz=")
    area = f"{region}-{fields['area'].lower()}" if fields.get("area") else None
    return region, area, tz


def _time_checks(plan: SessionPlan) -> None:
    f, ctx = plan.findings, plan.ctx
    tz = ZoneInfo(plan.tz)
    local = datetime.fromtimestamp(plan.start_u, tz)
    memo_start = ctx.fields.get("start")
    if memo_start:
        hh, mm = (int(x) for x in memo_start.split(":"))
        diff = abs((local.hour * 60 + local.minute + local.second / 60) - (hh * 60 + mm))
        diff = min(diff, 1440 - diff)
        plan.evidence["memo_start_diff_min"] = round(diff, 1)
        if diff > MEMO_START_TOL_MIN:
            f.risk(
                "R_MEMO_START",
                f"memo start={memo_start} but the data say {local:%H:%M:%S} {plan.tz} ({diff:.0f} min apart). "
                f"Wrong tz=, wrong phone clock, or memo line on the wrong file? (start= is a check only, never time evidence)",
            )
    if local.strftime("%Y%m%d") != ctx.day_date:
        f.risk("R_INBOX_DATE", f"session local date {local:%Y-%m-%d} != _inbox folder date {ctx.day_date}")


def _gps_checks(plan: SessionPlan) -> None:
    ctx, f = plan.ctx, plan.findings
    if not ctx.gpx:
        if "location" in REGIONS[plan.region_id].get("requires", []):
            raise ConversionError("E_GPS_REQUIRED", f"region={plan.region_id} needs a position: put the day's GPX track in {ctx.day_dir.name}/")
        f.risk("R_NO_GPX", "no GPX track in the day folder: session will have gps.source=none")
        return
    plan.gps_points = gpxmod.window_points(ctx.gpx, plan.start_u, plan.end_u)
    if not plan.gps_points:
        gap = gpxmod.nearest_fix_gap_s(ctx.gpx, plan.start_u, plan.end_u)
        msg = f"no GPX fix within 5 min of {utc_iso(plan.start_u)}..{utc_iso(plan.end_u)}" + (f"; nearest fix {gap / 60:.1f} min away" if gap is not None else "; track has no fixes")
        if "location" in REGIONS[plan.region_id].get("requires", []):
            raise ConversionError("E_GPS_REQUIRED", msg + f" (region {plan.region_id} needs a position)")
        f.risk("R_GPS_NO_FIX", msg)
    if plan.gps_points:
        p0 = min(plan.gps_points, key=lambda q: abs(q.t_utc - plan.start_u))
        mm = tz_location_mismatch(p0.lat, p0.lon, plan.start_u, plan.tz)
        if mm:
            f.risk(
                "R_TZ_LOCATION",
                f"time zone {plan.tz} is UTC{mm['offset_given_h']:+g} h but the GPS position is {mm['distance_km']} km from "
                f"{mm['nearest_zone']} (UTC{mm['offset_nearest_h']:+g} h): wrong tz= ? (file_mtime times would all shift)",
            )
    pin = gpxmod.pin_before(ctx.gpx, plan.start_u)
    plan.evidence["gpx_pin_offset_s"] = None if pin is None else round(plan.start_u - pin.t_utc, 1)


def _area_checks(plan: SessionPlan, opts: Options) -> None:
    """T-014b / QA E08: the GPX position must fit the memo area=; a GPX clock off by whole hours must be noticed."""
    f, ctx = plan.findings, plan.ctx
    if not ctx.gpx:
        return
    registry = opts.areas if opts.areas is not None else areasmod.load_registry()
    area_short = (ctx.fields.get("area") or "").lower()
    entry = registry.get((plan.region_id, area_short)) if area_short else None
    far = False
    if plan.gps_points and entry:
        chk = areasmod.area_check(entry, plan.gps_points)
        plan.evidence["area_check"] = dict(chk, area=area_short)
        far = chk["far"]
        if far:
            f.risk(
                "R_AREA_FAR",
                f"GPX median position {chk['median_lat']:.5f},{chk['median_lon']:.5f} is {chk['distance_m']:.0f} m from area={area_short} "
                f"(radius {chk['radius_m']:.0f} m, recon/io/areas.json): GPX clock off, wrong area=, or wrong day's GPX? "
                f"The session would be placed at the wrong spot. After checking: --allow-area-far",
            )
    elif plan.gps_points and area_short:
        f.info("W_AREA_UNKNOWN", f"WARNING: area={area_short} is not in the area registry ({plan.region_id}): the GPX position could not be checked "
               "against the place. Add a line to PATCHWORK_data/admin/areas.json (recon/README.md).")
    clk = areasmod.clock_check(ctx.gpx, plan.start_u, plan.end_u, entry, far)
    plan.evidence["gpx_clock_check"] = {k: clk[k] for k in ("overlap", "shift_h", "suspect")}
    if clk["suspect"]:
        f.risk("R_GPX_CLOCK_SUSPECT", f"{clk['reason']}. After checking the GPX file: --allow-gpx-clock-suspect")


def plan_line(ctx: LineContext, contributors: dict, opts: Options) -> SessionPlan:
    fields = ctx.fields
    src = ctx.source
    if not src.is_file():
        raise ConversionError("E_INBOX_FILE", f"{src.name} not found in {ctx.day_dir.name}/")
    kind = detect_kind(src)
    findings = Findings()
    region, area, tz = _region_and_tz(fields, findings)
    device = device_info(ctx.device_token)
    contributor, consent = consent_for(contributors, fields["who"], fields["scene"])
    plan = SessionPlan(ctx, kind, sha256_file(src), region, area, tz, device, contributor, consent, findings=findings)
    if kind == "video":
        _plan_video(plan, opts)
    elif kind == "nerfcapture":
        _plan_nerfcapture(plan)
    else:
        _plan_spike(plan)
    if kind != "spike":
        _gps_checks(plan)
        _area_checks(plan, opts)
    _time_checks(plan)
    return plan


def _plan_video(plan: SessionPlan, opts: Options) -> None:
    f = plan.findings
    probe = vl.probe_video(plan.ctx.source)
    plan.probe = probe
    if not probe.creation:
        raise ConversionError("E_VIDEO_TIME", f"{probe.path.name}: no creation time in the container: the session cannot be placed in time")
    by = {c.source: c for c in probe.creation}
    chosen = by.get("apple_creationdate") or by["quicktime_creation_time"]
    if len(by) == 2 and abs(by["apple_creationdate"].utc - by["quicktime_creation_time"].utc) > 2.0:
        f.risk(
            "R_VIDEO_TIME_DISAGREE",
            f"Apple creationdate {by['apple_creationdate'].raw} vs QuickTime creation_time {by['quicktime_creation_time'].raw} "
            f"differ by {by['apple_creationdate'].utc - by['quicktime_creation_time'].utc:+.1f} s",
        )
    if chosen.offset_s is not None:
        expect = local_tz_offset_s(chosen.utc, plan.tz)
        if abs(expect - chosen.offset_s) > 1:
            f.risk("R_TZ_OFFSET", f"phone wrote UTC{chosen.offset_s / 3600:+.2g} h but {plan.tz} is UTC{expect / 3600:+.2g} h at that time")
    model = probe.tags.get("com.apple.quicktime.model")
    if model and model.strip() != plan.device["model"]:
        f.risk("R_DEVICE_MISMATCH", f"video says model {model!r} but the _inbox folder is {plan.ctx.device_token} ({plan.device['model']})")
    if opts.video_time_anchor == "end":
        plan.start_u, pair_t = chosen.utc - probe.duration_s, probe.duration_s
        note = f"{chosen.source} {chosen.raw} taken as END of recording (--video-time-anchor end)"
    else:
        plan.start_u, pair_t = chosen.utc, 0.0
        note = f"{chosen.source} {chosen.raw} taken as start of recording"
    plan.end_u = plan.start_u + probe.duration_s
    plan.clock_sync = {
        "device_clock": "video_pts",
        "method": "container_metadata",
        "pairs": [{"t_device": pair_t, "utc": utc_iso(chosen.utc), "note": note[:200]}],
        "uncertainty_s": 1.0,
    }
    plan.rotation_check = vl.check_rotation(probe)
    if plan.rotation_check["status"] == "ambiguous":
        f.info("I_ROTATION_AMBIGUOUS", "WARNING: rotation check inconclusive (the first frame looks (nearly) the same turned any way, so a wrong rotation sign "
               f"could not be ruled out; display rotation {probe.rotation_deg} deg, diffs {plan.rotation_check['mean_abs_diff']}). Look at the preview: the scene must be upright.")
    cc = vl.check_content_upright(probe) if plan.ctx.fields.get("env") == "outdoor" else {"stored_upside_down": None, "votes_upright": 0, "votes_upside_down": 0, "frames_checked": 0}
    plan.rotation_check["content"] = cc  # T-014b / QA E10 (sky position vote; indoor lines are not judged)
    plan.rotation_check["stored_upside_down"] = cc["stored_upside_down"]
    if cc["stored_upside_down"]:
        f.risk("R_ROTATION_CONTENT", f"the picture looks upside down: clear sky is at the BOTTOM of {cc['votes_upside_down']} of {cc['frames_checked']} sampled upright frames "
               f"(rotation metadata {probe.rotation_deg} deg agrees with ffmpeg, so pixels and metadata contradict each other: frames would be stored upside down). "
               "Look at the file in QuickTime; if it really is upside down, re-export/re-record it. If it is fine (e.g. a reflection): --allow-upside-down")
    plan.evidence.update({"creation_times": [{"source": c.source, "raw": c.raw} for c in probe.creation], "time_anchor": opts.video_time_anchor})
    target = plan.ctx.fields.get("len")
    if target and probe.duration_s + 1.0 < 0.9 * int(target):  # T-011 E12: a 41 s clip labelled len=60 used to pass silently
        f.info("W_SHORT_CAPTURE", f"WARNING: memo len={target} but the video is {probe.duration_s:.1f} s (stopped early?): the evaluation "
               f"skips the {target} s cut for this session. Fix len= in the memo only if it was a typo.")
    n_est = int(probe.duration_s * opts.extract_fps)
    if n_est < 10:
        f.risk("R_FRAMES_FEW", f"{probe.duration_s:.1f} s at {opts.extract_fps} fps gives about {n_est} frames")


def _plan_nerfcapture(plan: SessionPlan) -> None:
    f = plan.findings
    ds = ncl.load_nerfcapture_zip(plan.ctx.source, plan.tz)
    plan.nc = ds
    if len(ds.frames) < 2:
        raise ConversionError("E_NC_EMPTY", f"{plan.ctx.source.name}: {len(ds.frames)} frame(s); at least 2 are needed")
    if ds.missing_images:
        f.risk("R_DROPPED_FRAMES", f"{len(ds.missing_images)} manifest frame(s) have no image and were dropped: {ds.missing_images[:10]}")
    if ds.orphan_images:
        f.info("I_NC_ORPHANS", f"{len(ds.orphan_images)} image(s) without a manifest entry not imported (End pressed while saving): {ds.orphan_images[:5]}")
    if ds.shuffled:
        f.info("I_NC_SHUFFLED", "transforms.json order differs from file-number order; frames ordered by file number (HD-13)")
    if ds.has_depth_entries:
        f.info("I_NC_DEPTH", "depth_path entries ignored (depth format unverified, ADR 0001 2)")
    sizes = {(fr.w, fr.h) for fr in ds.frames}
    if len(sizes) != 1:
        raise ConversionError("E_NC_SIZE", f"frames have different image sizes {sorted(sizes)}")
    clock = ncl.fit_clock(ds)
    plan.nc_clock = clock
    if clock["rms"] > CLOCK_RMS_RISK_S:
        f.risk("R_CLOCK_FIT", f"zip entry times vs ARKit timestamps: rms {clock['rms']:.2f} s")
    if len(ds.frames) < 10:
        f.risk("R_FRAMES_FEW", f"only {len(ds.frames)} frames")
    plan.start_u, plan.end_u = clock["start_u"], clock["end_u"]
    n = len(ds.frames)
    plan.clock_sync = {
        "device_clock": "arkit_frame_timestamp",
        "method": "file_mtime",
        "pairs": [
            {"t_device": clock["t_first"], "utc": utc_iso(clock["start_u"]), "note": f"fit of {n} zip entry times ({plan.tz}), rms {clock['rms']:.2f} s"},
            {"t_device": clock["t_last"], "utc": utc_iso(clock["end_u"])},
        ],
        "uncertainty_s": 1.0,
    }
    plan.evidence.update({"clock_offset_s": round(clock["offset"], 3), "clock_rms_s": round(clock["rms"], 3), "zip": ds.summary()})


def _plan_spike(plan: SessionPlan) -> None:
    exp = spl.load_spike_zip(plan.ctx.source)
    plan.spike = exp
    m, fields = exp.meta, plan.ctx.fields
    mism = []
    for key, mkey in (("region", "region_id"), ("scene", "scene_code"), ("method", "method_code"), ("env", "environment")):
        if m.get(mkey) != fields[key]:
            mism.append(f"{key}={fields[key]} vs meta {mkey}={m.get(mkey)}")
    if (m.get("contributor") or {}).get("pseudonym_id") != fields["who"]:
        mism.append(f"who={fields['who']} vs meta contributor {(m.get('contributor') or {}).get('pseudonym_id')}")
    if (m.get("device") or {}).get("id") != plan.ctx.device_token:
        mism.append(f"_inbox device {plan.ctx.device_token} vs meta device.id {(m.get('device') or {}).get('id')}")
    if plan.area_id and m.get("area_id") not in (None, plan.area_id):
        mism.append(f"area {plan.area_id} vs meta area_id {m.get('area_id')}")
    mtz = (m.get("time") or {}).get("timezone")
    if mtz and fields.get("tz") and mtz != fields["tz"]:
        mism.append(f"tz={fields['tz']} vs meta time.timezone {mtz}")
    if mism:
        raise ConversionError("E_MEMO_MISMATCH", "memo line and spike meta.json disagree: " + "; ".join(mism))
    try:
        plan.start_u = parse_utc(m["time"]["start_utc"]).timestamp()
        plan.end_u = parse_utc(m["time"]["end_utc"]).timestamp()
    except (KeyError, TypeError, ValueError) as exc:
        raise ConversionError("E_SPIKE_META", f"meta.json time invalid ({exc})") from exc
    plan.tz = mtz or plan.tz
    plan.clock_sync = m.get("clock_sync", {})
    plan.preferred_id = m.get("session_id")
    plan.evidence["spike"] = exp.summary()


# --------------------------------------------------------------------------
# Session ids (HD-07): {UTC date of start}_{device}_{seq}; seq over all regions
# --------------------------------------------------------------------------


def existing_ids(out_root: Path) -> set[str]:
    ids = set()
    if out_root.is_dir():
        for reg in out_root.iterdir():
            if reg.is_dir() and not reg.name.startswith(("_", ".")):
                ids.update(d.name for d in reg.iterdir() if d.is_dir() and SESSION_DIR_RE.match(d.name))
    return ids


def allocate_ids(plans: list[SessionPlan], out_root: Path) -> None:
    """Assign ids in start-time order. Spike zips are re-numbered too (HUB: T-005 CR-2): the phone
    numbers its exports on its own, so two zips of one day can carry the same seq."""
    taken = existing_ids(out_root)
    for p in sorted(plans, key=lambda p: p.start_u):
        prefix = f"{p.date}_{p.ctx.device_token}_"
        seqs = [int(i[-3:]) for i in taken if i.startswith(prefix)]
        nxt = max(seqs, default=0) + 1
        if nxt > 999:
            raise ConversionError("E_SEQ", f"no free seq for {prefix}")
        p.session_id = f"{prefix}{nxt:03d}"
        taken.add(p.session_id)
        if p.kind == "spike" and p.preferred_id and p.preferred_id != p.session_id:
            p.findings.info("I_SPIKE_RENUMBERED", f"spike id {p.preferred_id} -> {p.session_id} (meta.json session_id rewritten)")


# --------------------------------------------------------------------------
# Phase 2: build
# --------------------------------------------------------------------------


def _save_jpeg(path: Path, rgb: np.ndarray, quality: int) -> None:
    Image.fromarray(rgb).save(path, "JPEG", quality=quality)


def _decode(data: bytes) -> np.ndarray:
    with Image.open(io.BytesIO(data)) as im:
        return np.asarray(im.convert("RGB"))


def _copy_raw(src: Path, raw_dir: Path) -> None:
    dst = raw_dir / src.name
    shutil.copy2(src, dst)
    if dst.stat().st_size != src.stat().st_size:
        raise ConversionError("E_RAW_COPY", f"copy of {src.name} to raw/ is incomplete")


def _write_text(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


def _common_meta(plan: SessionPlan, app: dict) -> dict:
    fields = plan.ctx.fields
    meta = {
        "schema_version": SCHEMA_VERSION,
        "session_id": plan.session_id,
        "session_uuid": str(uuid.uuid5(UUID_NS, f"patchwork-session/sha256:{plan.source_sha256}")),
        "region_id": plan.region_id,
    }
    if plan.area_id:
        meta["area_id"] = plan.area_id
    dev = {"id": plan.device["id"], "model": plan.device["model"], "platform": plan.device["platform"]}
    if plan.device.get("os_version"):
        dev["os_version"] = plan.device["os_version"]
    dev["has_lidar"] = plan.device["has_lidar"]
    meta.update(
        {
            "device": dev,
            "app": dict(app, converter={"name": CONVERTER_NAME, "version": CONVERTER_VERSION}),
            "time": {"start_utc": utc_iso(plan.start_u), "end_utc": utc_iso(plan.end_u), "timezone": plan.tz},
            "clock_sync": plan.clock_sync,
            "contributor": plan.contributor,
            "consent": plan.consent,
            "environment": fields["env"],
            "scene_code": fields["scene"],
            "method_code": fields["method"],
        }
    )
    return meta


def _gps_block(plan: SessionPlan, out: Path) -> dict:
    if plan.gps_points:
        _write_text(out / "gps.csv", gpxmod.gps_csv_text(plan.gps_points))
        creator = next((g.creator for g in plan.ctx.gpx if g.track), "unknown")
        return {"source": "gpx_logger", "app": {"name": creator[:80] or "unknown"}, "altitude_reference": gpxmod.ALTITUDE_REFERENCE}
    return {"source": "none"}


def _video_app(plan: SessionPlan) -> dict:
    probe: vl.VideoProbe = plan.probe
    hint = (plan.ctx.fields.get("app") or "").lower()
    name = plan.ctx.source.name
    software = probe.tags.get("com.apple.quicktime.software")
    make = probe.tags.get("com.apple.quicktime.make")
    w, h = probe.upright_size
    mode = f"video {w}x{h} {probe.fps:g} fps"
    if hint == "blackmagic" or (not hint and re.match(r"^A\d{3}_C\d{3}", name)):
        enc = str(probe.tags.get("encoder") or "")
        ver = re.search(r"(\d+\.\d+(?:\.\d+)?)", enc) if "blackmagic" in enc.lower() else None
        return {"name": "Blackmagic Camera", "version": ver.group(1) if ver else "unrecorded", "mode": mode}
    if hint == "camera" or (not hint and make == "Apple"):
        if software and make == "Apple":
            plan.device["os_version"] = str(software)[:40]
        return {"name": "Camera", "version": f"iOS {software}" if software else "unrecorded", "mode": mode}
    return {"name": hint or "unknown video app", "version": "unrecorded", "mode": mode}


def _build_video(plan: SessionPlan, out: Path, blurrer: FrameBlurrer, opts: Options, roles: dict, metadata: dict) -> dict:
    probe: vl.VideoProbe = plan.probe
    rows = ["frame_id,t_device"]
    n = 0
    w0 = h0 = None
    for i, t, rgb in vl.iter_frames(plan.ctx.source, opts.extract_fps, autorotate=True):
        if (rgb.shape[1], rgb.shape[0]) != probe.upright_size:
            raise ConversionError("E_VIDEO_ROTATION", f"frame {i} is {rgb.shape[1]}x{rgb.shape[0]}, expected upright {probe.upright_size}")
        img, _ = blurrer.process(rgb, i, 0)  # ffmpeg frames are upright already
        _save_jpeg(out / "rgb" / f"{i:06d}.jpg", img, opts.jpeg_quality)
        rows.append(f"{i},{fmt_num(t, 6)}")
        n += 1
        w0, h0 = rgb.shape[1], rgb.shape[0]
    if n == 0:
        raise ConversionError("E_VIDEO_DECODE", f"{plan.ctx.source.name}: no frames extracted")
    _write_text(out / "frames.csv", "\n".join(rows) + "\n")
    roles[plan.ctx.source.name] = "capture_video"
    metadata[plan.ctx.source.name] = probe.summary()
    meta = _common_meta(plan, _video_app(plan))
    meta["device"].update({k: v for k, v in (("os_version", plan.device.get("os_version")),) if v})
    capture = {"pose_source": opts.video_pose_source, "frame_selection": "interval"}
    if plan.ctx.fields.get("len"):
        capture["target_duration_s"] = int(plan.ctx.fields["len"])
    capture.update(
        {
            "rgb": {"format": "jpg", "count": n},
            "has_depth": False,
            "has_imu": False,
            "stabilization": plan.ctx.fields.get("stab", "unknown"),
            "video": {
                "file": f"raw/{plan.ctx.source.name}",
                "container": probe.container,
                "width": probe.width,
                "height": probe.height,
                "fps": probe.fps,
                "duration_s": probe.duration_s,
                "rotation_deg": probe.rotation_deg,
                "codec": probe.codec,
                "extraction": {"fps": opts.extract_fps, "rotation_applied": True, "scale": 1.0, "tool": tool_version("ffmpeg")},
            },
        }
    )
    meta["capture"] = capture
    meta["gps"] = _gps_block(plan, out)
    plan.evidence["frames_extracted"] = n
    plan.evidence["frame_size"] = [w0, h0]
    return meta


def _build_nerfcapture(plan: SessionPlan, out: Path, blurrer: FrameBlurrer, roles: dict, metadata: dict) -> dict:
    ds: ncl.NcDataset = plan.nc
    ks = session_orientations([fr.c2w for fr in ds.frames])
    lines = [POSES_HEADER]
    intr_lines = ["frame_id,fx,fy,cx,cy"]
    byname = {fr.image_name: (fr, k) for fr, k in zip(ds.frames, ks)}
    for name, data in ncl.read_image_bytes(ds.zip_path, [fr.image_name for fr in ds.frames]):
        fr, k = byname[name]
        rgb = _decode(data)
        if (rgb.shape[1], rgb.shape[0]) != (fr.w, fr.h):
            raise ConversionError("E_NC_SIZE", f"images/{fr.frame_id}: image is {rgb.shape[1]}x{rgb.shape[0]} but transforms.json says {fr.w}x{fr.h}")
        img, changed = blurrer.process(rgb, fr.frame_id, k)
        dst = out / "rgb" / f"{fr.frame_id:06d}.png"
        if changed:
            Image.fromarray(img).save(dst, "PNG")
        else:
            dst.write_bytes(data)  # untouched frame: bytes as in the zip (ADR 0001 5.1)
        pos, q = cv.matrix_to_pose(fr.c2w)
        lines.append(",".join([str(fr.frame_id), fmt_num(fr.timestamp, 6)] + [fmt_num(v) for v in pos] + [fmt_num(v) for v in q]))
        intr_lines.append(f"{fr.frame_id},{fmt_num(fr.fx, 6)},{fmt_num(fr.fy, 6)},{fmt_num(fr.cx, 6)},{fmt_num(fr.cy, 6)}")
    _write_text(out / "poses.csv", "\n".join(lines) + "\n")
    f0 = ds.frames[0]
    varies = any(abs(fr.fx - f0.fx) > 1e-6 or abs(fr.fy - f0.fy) > 1e-6 or abs(fr.cx - f0.cx) > 1e-6 or abs(fr.cy - f0.cy) > 1e-6 for fr in ds.frames)
    if varies:
        _write_text(out / "intrinsics_frames.csv", "\n".join(intr_lines) + "\n")
    write_json(
        out / "intrinsics.json",
        {
            "model": "pinhole",
            "width": f0.w,
            "height": f0.h,
            "fx": f0.fx,
            "fy": f0.fy,
            "cx": f0.cx,
            "cy": f0.cy,
            "varies_per_frame": varies,
            "source": {"type": "arkit_camera_intrinsics", "original_width": f0.w, "original_height": f0.h, "note": f"NeRFCapture fl_x/fl_y/cx/cy of frame {f0.frame_id} (ARCamera.intrinsics)"},
        },
    )
    roles[plan.ctx.source.name] = "capture_nerfcapture_zip"
    metadata[plan.ctx.source.name] = ds.summary()
    meta = _common_meta(plan, {"name": "NeRFCapture", "version": "unrecorded", "mode": "offline"})
    capture = {"pose_source": "arkit", "frame_selection": "manual"}
    if plan.ctx.fields.get("len"):
        capture["target_duration_s"] = int(plan.ctx.fields["len"])
    capture.update({"rgb": {"format": "png", "count": len(ds.frames)}, "has_depth": False, "has_imu": False})
    meta["capture"] = capture
    meta["gps"] = _gps_block(plan, out)
    meta["world_frame"] = {"type": "arkit_gravity", "heading": "arbitrary"}
    meta["pose_convention"] = dict(cv.POSE_CONVENTION)
    plan.evidence["orientation_k"] = sorted(set(ks))
    return meta


def _build_spike(plan: SessionPlan, out: Path, blurrer: FrameBlurrer, opts: Options, roles: dict, metadata: dict) -> dict:
    exp: spl.SpikeExport = plan.spike
    with zipfile.ZipFile(exp.zip_path) as zf:
        for rel, member in exp.files.items():
            if rel != "meta.json":
                (out / rel).write_bytes(zf.read(member))  # contract files byte for byte
        poses = {}
        if (out / "poses.csv").is_file():
            with open(out / "poses.csv", newline="", encoding="utf-8-sig") as fh:
                for row in csv.DictReader(fh):
                    try:
                        poses[int(row["frame_id"])] = cv.pose_to_matrix([float(row[c]) for c in ("tx", "ty", "tz")], [float(row[c]) for c in ("qx", "qy", "qz", "qw")])
                    except (KeyError, ValueError):
                        continue
        ids = [fid for fid, _, _ in exp.images]
        mats = [poses.get(fid) for fid in ids]
        ks_known = session_orientations([m for m in mats if m is not None]) if any(m is not None for m in mats) else []
        mode = max(set(ks_known), key=ks_known.count) if ks_known else 0
        it = iter(ks_known)
        ks = [next(it) if m is not None else mode for m in mats]
        for (fid, ext, member), k in zip(exp.images, ks):
            data = zf.read(member)
            img, changed = blurrer.process(_decode(data), fid, k)
            dst = out / "rgb" / f"{fid:06d}.{ext}"
            if changed:
                if ext == "png":
                    Image.fromarray(img).save(dst, "PNG")
                else:
                    _save_jpeg(dst, img, opts.jpeg_quality)
            else:
                dst.write_bytes(data)
    roles[plan.ctx.source.name] = "capture_spike_zip"
    metadata[plan.ctx.source.name] = exp.summary()
    meta = json.loads(json.dumps(exp.meta))
    meta["session_id"] = plan.session_id
    meta.setdefault("app", {})["converter"] = {"name": CONVERTER_NAME, "version": CONVERTER_VERSION}
    meta["contributor"] = plan.contributor  # tier from the registry
    meta["consent"] = plan.consent  # signed-form record on the Mac is authoritative
    if plan.area_id and "area_id" not in meta:
        meta["area_id"] = plan.area_id
    if plan.ctx.fields.get("note"):
        meta["notes"] = ((meta.get("notes") or "") + " | memo: " + plan.ctx.fields["note"]).strip(" |")[:2000]
    return meta


def build_session(plan: SessionPlan, out_root: Path, staging_root: Path, backend, opts: Options) -> dict:
    """Build, blur, validate and place one session. Returns a result dict; raises ConversionError."""
    sid = plan.session_id
    assert sid
    final = out_root / plan.region_id / sid
    if final.exists():
        raise ConversionError("E_EXISTS", f"{final} already exists")
    stage = staging_root / plan.region_id / sid
    if stage.exists():
        shutil.rmtree(stage)
    for d in ("rgb", "raw", "privacy"):
        (stage / d).mkdir(parents=True)
    try:
        roles: dict[str, str] = {}
        metadata: dict[str, dict] = {}
        _copy_raw(plan.ctx.source, stage / "raw")
        if plan.kind != "spike":
            for g in plan.ctx.gpx:  # ADR 0001 5.1/5.3: the day's GPX also goes to raw/
                _copy_raw(g.path, stage / "raw")
                roles[g.path.name] = "gpx_day_track"
                metadata[g.path.name] = g.summary()
        blurrer = FrameBlurrer(backend)
        if plan.kind == "video":
            meta = _build_video(plan, stage, blurrer, opts, roles, metadata)
        elif plan.kind == "nerfcapture":
            meta = _build_nerfcapture(plan, stage, blurrer, roles, metadata)
        else:
            meta = _build_spike(plan, stage, blurrer, opts, roles, metadata)
        n = meta["capture"]["rgb"]["count"]
        report = blurrer.report(n)
        if report["frames_processed"] != n:
            raise ConversionError("E_BLUR_INCOMPLETE", f"blur processed {report['frames_processed']} of {n} frames")
        from recon.io.export import stamp_frame_hashes

        stamp_frame_hashes(stage, report)  # T-011 E16: bind the report to the exact bytes written after the blur
        write_json(stage / "privacy" / "blur_report.json", report)
        binfo = report["backend"]
        meta["privacy"] = {
            "faces_blurred": True,
            "plates_blurred": True,
            "method": f"{binfo.get('name')} before write; {report['detections']['face']} face / {report['detections']['license_plate']} plate boxes; privacy/blur_report.json"[:120],
        }
        if plan.kind != "spike" and plan.ctx.fields.get("note"):
            meta["notes"] = plan.ctx.fields["note"][:2000]
        ext = meta.setdefault("extensions", {})
        ext["recon_converter"] = {
            "converter": {"name": CONVERTER_NAME, "version": CONVERTER_VERSION},
            "source": {"file": plan.ctx.source.name, "sha256": plan.source_sha256, "inbox_day": plan.ctx.day_dir.name, "memo_line": plan.ctx.line_no, "kind": plan.kind},
            "evidence": plan.evidence,
            "rotation_check": plan.rotation_check,
            "findings": plan.findings.to_list(),
            "accepted_risks": [f.code for f in plan.findings.risks],  # a line with risks only gets here when every risk was released
        }
        write_json(stage / "meta.json", meta)
        rawman.write_manifest(stage, rawman.build_manifest(stage / "raw", roles, metadata, sid))
        rep = validate_session(stage, check_parent=True)
        if not rep.ok:
            raise ConversionError("E_VALIDATE", "contracts/validate.py rejected the session: " + "; ".join(str(i) for i in rep.errors[:8]))
        risky = [w for w in rep.warnings if w.code not in BENIGN_VALIDATOR_WARNINGS]
        for w in risky:
            plan.findings.risk("R_VALIDATOR_WARNING", str(w))
        if risky and not opts.accept_warnings:
            raise ConversionError("E_RISK", "validator warnings (use --accept-warnings after checking): " + "; ".join(str(w) for w in risky))
        if risky:  # record the accepted validator warnings too
            meta["extensions"]["recon_converter"]["accepted_risks"] = [f.code for f in plan.findings.risks]
            meta["extensions"]["recon_converter"]["findings"] = plan.findings.to_list()
            write_json(stage / "meta.json", meta)
        final.parent.mkdir(parents=True, exist_ok=True)
        try:
            stage.rename(final)
        except OSError:  # different volume: copy then remove
            shutil.copytree(stage, final)
            shutil.rmtree(stage)
        return {
            "session": f"{plan.region_id}/{sid}",
            "path": str(final),
            "frames": n,
            "faces": report["detections"]["face"],
            "plates": report["detections"]["license_plate"],
            "blur_seconds": report["seconds_total"],
            "validator_warnings": [str(w) for w in rep.warnings],
        }
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise
