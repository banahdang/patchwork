"""Write a live session to disk in the layout of the session contract (``contracts/``), as it happens.

    <root>/zz-misc/<YYYYMMDD>_<device>_<seq>/
        rgb/000000.jpg ...        the received JPEG bytes, unchanged
        poses.csv | frames.csv    device poses (WebXR) | only times (getUserMedia)
        intrinsics.json, intrinsics_frames.csv (only if they vary), gps.csv
        meta.json
        net/frames.csv            arrival times and stamps, written while streaming (survives a crash)
        net/latency.json, net/run.json, net/clock.json, net/map_final.npz

"Close to" the contract, not a valid contract session, on purpose. The validator rejects it with

* ``E_PRIVACY_BLUR``: frames are not blurred in this development stage, and meta.json says so (faces_blurred false).
* ``E_CONSENT``: consent.status is ``pending``; nobody recorded a consent form for this capture.
* getUserMedia only: ``E_POSE_SOURCE`` / ``E_CLOCK_SYNC``. Contract 1.2 knows pose-less sessions only as videos.

So such a folder cannot slip into the shared store. ``live.net.source.RecordedSource`` replays it.
"""

from __future__ import annotations

import csv
import io
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from PIL import Image

from contracts import conventions as cv
from live.net.protocol import FrameIn

REGION = "zz-misc"
NET_FIELDS = ["frame_id", "t_device", "arrival", "t_capture_ms", "t_send_ms", "t_recv_ms", "t_release_ms", "bytes", "w", "h", "t_capture_src"]
MIN_SIDE = 32


def _iso(utc_ms: float) -> str:
    return datetime.fromtimestamp(utc_ms / 1000.0, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{int(utc_ms) % 1000:03d}Z"


def device_token(model: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(model).lower()).strip("-")[:20].strip("-")
    return s if len(s) >= 2 else "phone"


def readable(f: FrameIn) -> bool:
    """The JPEG decodes completely and has the size its header names (one broken picture used to end the session, QA L-006 L2)."""
    try:
        with Image.open(io.BytesIO(f.jpeg)) as im:
            if im.format != "JPEG" or im.size != (f.w, f.h):  # before decoding: the size is bounded by the protocol
                return False
            im.load()
        return True
    except Exception:  # noqa: BLE001 - whatever the decoder says about bytes from the network
        return False


class SessionRecorder:
    def __init__(self, root: Path, hello: dict, area_id: str = "zz-misc-live", scene_code: str = "S9", method_code: str = "M2", tz: str = "Europe/Stockholm"):
        self.hello, self.area_id, self.scene_code, self.method_code, self.tz = hello, area_id, scene_code, method_code, tz
        dev = hello.get("device") or {}
        self.model = str(dev.get("model") or "unknown phone")[:80]
        self.device_id = device_token(dev.get("id") or self.model)
        self.pair = (float(hello["clock"]["t_ms"]), float(hello["clock"]["utc_ms"]))
        self.webxr = hello["capture"]["mode"] == "webxr"
        day = datetime.fromtimestamp(self.pair[1] / 1000.0, timezone.utc).strftime("%Y%m%d")
        base = Path(root) / REGION
        base.mkdir(parents=True, exist_ok=True)
        for k in range(1, 1000):
            self.session_id = f"{day}_{self.device_id}_{k:03d}"
            self.dir = base / self.session_id
            try:
                self.dir.mkdir()
                break
            except FileExistsError:
                continue
        else:
            raise RuntimeError("999 sessions of this device today")
        (self.dir / "rgb").mkdir()
        (self.dir / "net").mkdir()
        self._f = open(self.dir / "net" / "frames.csv", "w", newline="", encoding="utf-8")
        self._csv = csv.writer(self._f)
        self._csv.writerow(NET_FIELDS)
        self.stored: dict = {}  # seq -> FrameIn without its JPEG
        self.size: Optional[tuple] = None
        self.gps: list = []

    def why_not(self, f: FrameIn) -> Optional[str]:
        if min(f.w, f.h) < MIN_SIDE:
            return "too_small"
        if self.size is not None and (f.w, f.h) != self.size:
            return "size_changed"  # the phone was turned: one session = one image size
        return None if readable(f) else "bad_image"

    def store(self, f: FrameIn, arrival: float, t_recv: float, t_release: float) -> Path:
        if self.size is None:
            self.size = (f.w, f.h)
        p = self.dir / "rgb" / f"{f.seq:06d}.jpg"
        p.write_bytes(f.jpeg)
        self._csv.writerow([f.seq, f"{f.t:.6f}", f"{arrival:.6f}", f"{f.t_capture:.3f}", f"{f.t_send:.3f}", f"{t_recv:.3f}", f"{t_release:.3f}",
                            len(f.jpeg), f.w, f.h, f.capture_time_source])
        self._f.flush()
        if f.gps:
            if not self.gps or f.gps["t_utc"] > self.gps[-1]["t_utc"]:
                self.gps.append(f.gps)
        f.jpeg = b""
        self.stored[f.seq] = f
        return p

    def finalize(self) -> Optional[Path]:
        self._f.close()
        fr = [self.stored[k] for k in sorted(self.stored)]
        if not fr:
            return None
        posed = all(f.pose is not None for f in fr)
        with open(self.dir / ("poses.csv" if posed else "frames.csv"), "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["frame_id", "t_device"] + (["tx", "ty", "tz", "qx", "qy", "qz", "qw"] if posed else []))
            for f in fr:
                w.writerow([f.seq, f"{f.t:.6f}"] + ([f"{v:.9f}" for v in (*f.pose[0], *f.pose[1])] if posed else []))
        self._intrinsics(fr)
        if self.gps:
            cols = ["t_utc", "lat", "lon", "alt", "h_acc", "v_acc", "speed", "heading"]
            with open(self.dir / "gps.csv", "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(cols)
                for g in self.gps:
                    w.writerow([f"{g['t_utc']:.3f}", f"{g['lat']:.7f}", f"{g['lon']:.7f}"] + ["" if g[c] is None else f"{g[c]:.3f}" for c in cols[3:]])
        (self.dir / "meta.json").write_text(json.dumps(self._meta(fr, posed), indent=2, ensure_ascii=False), encoding="utf-8")
        return self.dir

    def _intrinsics(self, fr: list) -> None:
        if any(f.intrinsics is None for f in fr):
            return
        keys = ("fx", "fy", "cx", "cy")
        rows = [[f.intrinsics[k] for k in keys] for f in fr]
        varies = any(r != rows[0] for r in rows)
        src = {"type": "webxr_projection_matrix", "projection_matrix": fr[0].projection} if fr[0].projection else {"type": "estimated"}
        obj = {"model": "pinhole", "width": fr[0].w, "height": fr[0].h, **dict(zip(keys, rows[0])), "source": src}
        if varies:
            obj["varies_per_frame"] = True
            with open(self.dir / "intrinsics_frames.csv", "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["frame_id", *keys])
                w.writerows([f.seq, *(repr(float(v)) for v in r)] for f, r in zip(fr, rows))
        (self.dir / "intrinsics.json").write_text(json.dumps(obj, indent=2), encoding="utf-8")

    def _meta(self, fr: list, posed: bool) -> dict:
        t0, u0 = self.pair
        utc = lambda f: u0 + (f.t_capture - t0)  # noqa: E731 - phone clock -> phone UTC
        dev = self.hello.get("device") or {}
        android = "android" in str(dev.get("platform", "")).lower()
        env = "indoor" if int(self.scene_code[1:]) >= 9 else "outdoor"
        m = {
            "schema_version": "1.2.0", "session_id": self.session_id, "session_uuid": str(uuid.uuid4()), "region_id": REGION, "area_id": self.area_id,
            "device": {"id": self.device_id, "model": self.model, "platform": "desktop" if dev.get("platform") == "desktop" else "android" if android else "ios"},
            "app": {"name": "patchwork-live-net", "version": str(self.hello.get("v")), "mode": self.hello["capture"]["mode"],
                    "runtime": str(dev.get("ua") or "")[:120]},
            "time": {"start_utc": _iso(int(utc(fr[0]) - 1)), "end_utc": _iso(int(utc(fr[-1]) + 1)), "timezone": self.tz},
            "clock_sync": {"device_clock": "webxr_performance_now", "method": "native_pair",
                           "pairs": [{"t_device": round(t0 / 1000.0, 6), "utc": _iso(u0), "note": "session start (phone wall clock)"}], "uncertainty_s": 0.05},
            "contributor": {"pseudonym_id": "p-unassigned", "tier": "team"},
            "consent": {"status": "pending", "basis": "team_internal", "form_version": "none", "recorded_utc": _iso(u0), "research_use": False, "public_release": False},
            "environment": env, "scene_code": self.scene_code, "method_code": self.method_code,
            "capture": {"pose_source": "arcore" if posed and self.webxr else "none", "frame_selection": "interval", "rgb": {"format": "jpg", "count": len(fr)}},
            "gps": {"source": "browser_geolocation", "altitude_reference": "wgs84_ellipsoid"} if self.gps else {"source": "none"},
            "privacy": {"faces_blurred": False, "plates_blurred": False, "method": "none: live module development recording (L-006)"},
            "extensions": {"live_net": {"development_recording": True, "unblurred": True, "capture": self.hello["capture"],
                                        "defaults_not_facts": ["scene_code", "method_code", "environment", "contributor", "consent"],
                                        "index": "net/frames.csv", "replay": "python3 -m live.net.replay <this folder>"}},
            "notes": "Live development recording. NOT blurred, no consent record: do not move into the shared session store.",
        }
        if posed and self.webxr:
            m["world_frame"] = {"type": "webxr_local" if self.hello["capture"].get("reference_space") == "local" else "webxr_local_floor", "heading": "arbitrary"}
            m["pose_convention"] = cv.POSE_CONVENTION
        return m
