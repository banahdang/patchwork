"""Live server: serves the phone page, receives camera frames, runs the unchanged pipeline, sends the map back.

    python3 -m live.net.server --method SYN-PTS --truth <truth.npz> --out /tmp/pw_net          # CPU stand-in, localhost
    python3 -m live.net.server --method FF-MA --runner resident --device cuda --host 0.0.0.0 --port 8000 --out <dir>

One process, one port (HTTP + WebSocket ``/ws``), one capture session at a time (v0). The model is loaded once at
start and stays loaded between sessions. Threads: the event loop (network, recording, clocks) and one pipeline thread.
Phones need HTTPS for the camera: put a TLS proxy or tunnel in front, or pass --cert / --key (README section 3).
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import os
import secrets
import shutil
import ssl
import subprocess
import sys
import threading
import time
import traceback
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Optional

import numpy as np

from live import accuracy, final, material, mesh, options, remake
from live.breakdown import compute_parts
from live.controls import PRESETS, Settings, from_preset
from live.evaluate import keyframe_report, load_report
from live.net import ACCEPTED_VERSIONS, PROTOCOL, PROTOCOL_VERSION, SCHEMA
from live.net import protocol as P
from live.net.observe import ObservedCaller, run_observed
from live.net.recorder import SessionRecorder
from live.net.result import Results, build
from live.net.source import NetworkSource
from live.net.timing import ClockSync, LatencyLog, server_ms, t2_delay
from live.net.ws import WebSocket, WsClosed, parse_headers, upgrade_response
from live.preview import PREVIEW_INDEX, quality
from live.publish import map_snapshot
from live.refiner import STUB_MODEL
from live.run import GRID_POINTS_PER_FRAME, _clean, run_digest
from live.schedule import BudgetScheduler, SegmentSettings, job_of
from live.window import REPO, accel_report

WEB = Path(__file__).resolve().parent / "web"
APP = Path(__file__).resolve().parents[1] / "app"  # the front end; may be missing: then there is no /app/
WORK_LOGS = {".log", ".pid"}  # of the worker processes: all that stays in the work folder between two sessions
STATIC = {"/": ("index.html", "text/html; charset=utf-8"), "/index.html": ("index.html", "text/html; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8"), "/xr.js": ("xr.js", "text/javascript; charset=utf-8")}
HEADERS = ("Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nReferrer-Policy: no-referrer\r\n"
           "Permissions-Policy: camera=(self), geolocation=(self), xr-spatial-tracking=(self)\r\n"
           "Content-Security-Policy: default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' blob: data:; media-src 'self' blob: mediastream:; "
           "connect-src 'self' ws: wss:\r\n")
APP_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".json": "application/json"}
REFINED_POINTS = 100_000  # of a segment in the result files (the live message has ``t2_points``)
MAX_CLOCK_SAMPLES = 5000  # of a session (the page sends one every 2 s)


@dataclass
class ServerConfig:
    out: Path
    method: str = "SYN-PTS"
    runner: str = "inproc"
    device: str = "cpu"
    truth: Optional[Path] = None
    weights: Optional[str] = None
    settings: Settings = field(default_factory=lambda: from_preset("preview", warm_start=3))
    host: str = "127.0.0.1"
    port: int = 0  # 0 = any free port
    token: Optional[str] = None
    cert: Optional[Path] = None
    key: Optional[Path] = None
    reorder_wait_s: float = 0.4
    resume_timeout_s: float = 30.0
    idle_timeout_s: float = 15.0
    max_points: int = 40_000  # points per map message
    send_format: str = "full"  # full | compact (live.net.protocol)
    call_timeout_s: float = 120.0
    load_timeout_s: float = 1800.0
    warmup_size: tuple = (480, 640)
    recorder: dict = field(default_factory=dict)  # scene_code, method_code, tz, area_id
    # limits (L-007, QA L-006 M1 / L6). 0 = off for the session limits
    max_connections: int = 64  # open TCP connections
    max_pending: int = 16  # WebSockets that have not said a valid hello yet
    max_pending_client: int = 4  # of these, from one address (QA L-007 L3)
    hello_timeout_s: float = 10.0
    max_hello_bytes: int = 16 * 1024
    max_message_bytes: int = 2 * 2 ** 20  # after the hello: one frame
    auth_fails: int = 10  # wrong keys per client and minute, then refused unread
    max_session_s: float = 300.0
    max_frames: int = 1500
    max_session_bytes: int = 400 * 2 ** 20
    min_free_bytes: int = 2 ** 30  # on the disk of ``out``
    no_frame_timeout_s: float = 60.0  # a phone that only pings does not keep the server busy
    keep_finals: int = 8  # finished sessions whose result a phone can still fetch
    t2: bool = False  # refine finished segments while no frame waits (one more GPU process)
    t2_backend: str = "auto"
    t2_model: Optional[str] = None  # stub only: its modelled seconds, which it then really takes
    t2_after_s: float = 30.0  # after the phone stopped: refine what is left for at most this long
    t2_piece_s: float = 1.0  # while somebody films: a refinement piece without an answer for this long is given up, T2 is off for that session
    t2_points: int = 8000  # of a refined segment, sent to the phone
    accuracy: bool = False  # L-009: at the end of a session, live against one batch call (live.accuracy)
    accuracy_frames: int = 60
    accuracy_timeout_s: float = 60.0
    # L-010
    presets: dict = field(default_factory=dict)  # name -> Settings a session may ask for besides ``settings`` (options.session_presets)
    started_at: Optional[float] = None  # unix time from which this machine costs money; None = the start of the server
    price_per_h: Optional[float] = None  # USD
    commit: Optional[str] = None  # None = asked from git
    max_result_bytes: int = 32 * 2 ** 20
    result_part_bytes: int = 2 ** 20
    result_keep_s: float = 600.0
    keep_results: int = 2
    max_ahead: int = 30  # advice for clients that send faster than real time: hold on while ``backlog`` is above this
    app_dir: Path = APP  # the front end, served at /app/ if it is there
    # L-011
    mesh: bool = True  # sessions may ask for a mesh (options.mesh)
    mesh_timeout_s: float = 60.0  # after that it is given up; the photos stay that much longer at most
    max_mesh_bytes: int = 40 * 2 ** 20  # besides ``max_result_bytes``
    # L-012
    fine: bool = True  # sessions may ask for the calculation after the session (live.final), its point map, photos on the mesh, and the material
    final_timeout_s: float = 180.0  # of the model's calls and of what follows them in this process
    final_frames: int = final.PER_CALL  # in one call
    remake_timeout_s: float = 420.0  # of the process that makes the finer mesh (after a session, or for POST /api/remake)
    max_material_bytes: int = material.MAX_BYTES
    max_remake_bytes: int = remake.MAX_BYTES
    # S-001: behind a platform's proxy (live.net.space). The defaults are a server as before
    root_to_app: bool = False  # "/" leads to /app/
    shared_address: bool = False  # every client seems to come from the proxy's address, and cf-connecting-ip is whatever a client writes: count wrong keys together, never lock out the right key
    origins: tuple = ()  # pages of these addresses may read the answers (CORS), e.g. the entrance that switched this GPU on
    connect: tuple = ()  # addresses the page may ask besides its own (content policy)
    framed_by: Optional[str] = None  # who may show the pages in a frame (frame-ancestors); None = not said
    space: Optional[str] = None  # entrance | engine, told in /healthz
    switch: object = None  # live.net.gpu.GpuSwitch: GET / POST /api/gpu
    uploads: str = "none"  # what leaves this machine after a session (live.net.serve): none | metrics | maps (numbers and the point map). Never photos, never a mesh


def code_version() -> str:
    """The commit of this code: git, else the note in the bundle, else "unknown"."""
    try:
        r = subprocess.run(["git", "-C", str(REPO), "rev-parse", "--short=12", "HEAD"], capture_output=True, text=True, timeout=5)
        if r.returncode == 0:
            d = subprocess.run(["git", "-C", str(REPO), "status", "--porcelain", "--untracked-files=no", "--", "live", "recon", "contracts"], capture_output=True, text=True, timeout=10)
            return r.stdout.strip() + ("+changes" if d.stdout.strip() else "")
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        for ln in (REPO / "BUNDLE_INFO.txt").read_text(encoding="utf-8").splitlines()[:5]:
            if ln.startswith("git HEAD: "):
                return ln[10:22]
    except OSError:
        pass
    return "unknown"


class AuthGuard:
    """Counts wrong keys per client (address behind a tunnel: the header Cloudflare sets)."""

    def __init__(self, limit: int, window_s: float = 60.0):
        self.limit, self.window_ms, self.fails = limit, window_s * 1000.0, {}

    def _recent(self, who: str) -> list:
        now = server_ms()
        t = [x for x in self.fails.get(who, ()) if now - x < self.window_ms]
        if t:
            self.fails[who] = t
        else:
            self.fails.pop(who, None)
        return t

    def blocked(self, who: str) -> bool:
        return len(self._recent(who)) >= self.limit

    def fail(self, who: str) -> None:
        if len(self.fails) >= 1000 and who not in self.fails:
            self.fails.pop(next(iter(self.fails)))
        self.fails[who] = self._recent(who)[-self.limit:] + [server_ms()]


class _Images:
    """The one thing the T2 hand-over needs of a session: frame id -> picture on disk."""

    def __init__(self, folder: Path):
        self.folder = folder

    def __getitem__(self, f: int) -> Path:
        return self.folder / f"{int(f):06d}.jpg"


def refined_points(folder: Path, cap: int) -> tuple:
    """A refined segment as points for the phone: centres and base colours of its solid splats, an even sample. (points, colours, number of splats)"""
    from recon.eval.gaussians import SH_C0, read_ply

    g = read_ply(folder / "gaussians.ply")
    size = g.log_scales.max(1)
    i = np.flatnonzero((g.opacity_logit > 0.0) & (size <= np.quantile(size, 0.98)) & np.isfinite(g.means).all(1))  # opacity > 0.5, without the few huge ones
    i = i[:: max(1, int(np.ceil(len(i) / cap)))]
    return g.means[i], (np.clip(g.sh0[i] * SH_C0 + 0.5, 0, 1) * 255).round().astype(np.uint8), len(g)


def mesh_summary(files: dict) -> dict:
    """What the numbers say about a mesh of ``live.remake``."""
    info = json.loads(files["mesh.json"])
    part = lambda i, keys: None if i is None else {k: i.get(k) for k in keys if k in i}  # noqa: E731
    return {"surface": part(info["surface"], ("status", "watertight", "triangles", "mm_per_model_unit")), "print": part(info["print"], ("status", "why", "watertight", "triangles", "mm_per_model_unit", "wall_mm", "wall_cm", "wall_note")),
            "size_mm": info["size_mm"], "real_size": info["real_size"], "options": info["options"], "texture": info["texture"] and {k: info["texture"][k] for k in ("size", "patches", "seen_area")},
            "bytes": sum(len(b) for n, b in files.items() if n.startswith("m") and n not in (material.NAME, "map_final.ply")), "left_out": info["left_out"]}


class LiveSession:
    """One capture: outlives a dropped connection for ``resume_timeout_s``."""

    def __init__(self, server: "LiveServer", hello: dict, chosen: dict):
        """``chosen``: from ``LiveServer.choose``."""
        cfg = server.cfg
        self.settings, self.options = chosen["settings"], chosen["options"]
        self.mesh_kind = self.options.get("mesh", "off")  # only in ``options`` when asked for: a 0.2 client sees what it saw before
        self.server, self.cfg, self.loop = server, cfg, asyncio.get_running_loop()
        self.token = secrets.token_urlsafe(16)
        self.rec = SessionRecorder(cfg.out, hello, **cfg.recorder)
        self.clock = ClockSync()
        self.log = LatencyLog(self.clock)
        cap = self.rec.hello["capture"]
        self.source, self.pace = cap.get("source") or "camera", cap.get("pace") or "real"
        self.src = NetworkSource(self.rec, self.clock, cfg.reorder_wait_s, need_pose=self.rec.webxr, t_hello=server_ms(), pace=None if self.source == "camera" else self.pace)
        c, w = server.caller, self.settings.window  # the preset may ask for more points per call than the server's own
        c.frame_points_max, c.input_long_side, c.frame_grid_max = w.frame_points_max, w.input_long_side, self._grid()
        o = self.options
        self.fine = bool(o.get("final") or o.get("material") or "mesh_options" in o)  # L-012: the way over the material
        if self.mesh_kind != "off" or self.fine:
            c.frame_grid_max = max(c.frame_grid_max, mesh.GRID_PER_FRAME)
        self.mesh_files: dict = {}  # name -> bytes, for the result files
        self.mesh: Optional[dict] = None  # what became of it, for the final message
        self.final: Optional[dict] = None  # L-012: what became of the calculation after the session, and of the material
        self.material: Optional[dict] = None
        self.taken_over: dict = {}  # the comparison's batch call, for live.final
        self.step: tuple = (None, None)  # (what, share done) of the work after the session
        self.first_recv: Optional[float] = None
        self.kept_refined: list = []  # [(segment, points, colours)] for the result files
        self.enc = P.DeltaEncoder(cfg.max_points, cfg.send_format)
        self.ws: Optional[WebSocket] = None
        self.detached_at: Optional[float] = None
        self.last_heard = self.t_start = self.last_frame = server_ms()
        self.bytes_in = 0
        self.last_ws: Optional[WebSocket] = None
        self.n_connections = 0
        self.greeted: Optional[dict] = None  # the first connection as the server saw it (L-010)
        self.snap: Optional[P.MapSnapshot] = None  # newest, set by the pipeline thread
        self.new_map, self.shown = asyncio.Event(), asyncio.Event()
        self.map_id = 0
        self.layer: Optional[tuple] = None  # L-008: (preview id, provisional points), newest, set by the pipeline thread
        self.preview_id = 0
        self.new_preview, self.preview_shown = asyncio.Event(), asyncio.Event()
        self.preview_shown.set()
        self.covered = self.last_covers = -1  # newest update completely sent / on the wire now
        self.state = self.error = None
        self.phone_dropped = 0
        self.failed_calls = 0
        self.busy_since: Optional[float] = None
        self.last_load: Optional[float] = None  # ms of the last window call
        self.lane: dict = {}  # load of the last windows, what was skipped (live.evaluate.load_report), set by the pipeline thread
        self.sched: Optional[BudgetScheduler] = None  # L-009, set by the pipeline thread
        self.refined: list = []  # messages of the refined segments, for a phone that comes back
        self.refining: set = set()  # tasks that read and send one
        self.after: Optional[str] = None  # what is computed after the stream: t2 | accuracy
        self.accuracy: Optional[dict] = None
        self.cancelled = False  # L-010: the client wants no result
        self.over = False  # its result is out; the server only gets ready for the next one
        self.derived_left: Optional[int] = None  # files made from the photos that could not be deleted (LiveServer.clean_work), set before ``done``
        self.done = asyncio.Event()
        self.cleaned = asyncio.Event()
        self.stopped_by = None
        self.events: list = []
        self.thread = threading.Thread(target=self._pipeline, name="live-pipeline", daemon=True)
        self.tasks = [asyncio.create_task(c) for c in (self._ticker(), self._map_sender(), self._finisher())]
        if self.settings.window.preview:
            self.tasks.insert(0, asyncio.create_task(self._preview_sender()))
        self.pipeline_done = asyncio.Event()
        self.thread.start()

    def _grid(self) -> int:
        return GRID_POINTS_PER_FRAME if self.settings.map.align == "points" else 0

    # ------------------------------------------------------------------ pipeline thread
    def _pipeline(self) -> None:
        c = self.server.caller
        c.on_call = self._on_call
        try:
            kw = {}
            if self.options["refine"] and self.server.refiner is not None and self.server.refiner.alive:
                kw = {"keep_points": True, "scheduler": self._t2}
            if self.settings.window.preview:
                kw["on_preview"] = self._on_preview
            if self.mesh_kind != "off" or self.fine:
                kw["keep_depth"] = True
            self.state = run_observed(self.src, self.settings, c, self._on_update, **kw)
        except BaseException as exc:  # noqa: BLE001 - the recording must still be saved
            self.error = f"{type(exc).__name__}: {exc}"
            traceback.print_exc()
        finally:
            c.on_call = None
            self.loop.call_soon_threadsafe(self.pipeline_done.set)

    def _t2(self, st) -> BudgetScheduler:
        from types import SimpleNamespace

        from live.refine import link_images, write_initial

        root, cfg, sess, w = Path(self.cfg.out) / "_work" / "t2seg", SegmentSettings(), SimpleNamespace(rgb=_Images(self.rec.dir / "rgb")), self.server.refiner
        shutil.rmtree(root, ignore_errors=True)

        def write(seg):
            d = root / "live" / f"seg{seg.index}"
            write_initial(d / "init", st, seg.ids)
            link_images(d / "train", sess, seg.ids)

        def load():
            r = load_report(st, 5)
            return max(r["lane_load"] or 0.0, r["load"] or 0.0)

        def ready(seg):
            self.loop.call_soon_threadsafe(self._send_refined, seg, root / "live" / f"seg{seg.index}" / "out")

        self.sched = BudgetScheduler(cfg, st, w, write, job_of(root, cfg), w.ready.get("backend") == "stub", server_ms, load, self._after_s, ready,
                                     lambda: self.server.stopping or self.cancelled, self.cfg.t2_piece_s)
        return self.sched

    def _after_s(self) -> float:
        """How long the refinement may go on after the last picture. A film sent faster than real time has had fewer pauses for it: then as long as
        the whole does not take longer than the film."""
        s = self.cfg.t2_after_s
        if self.pace == "max" and self.first_recv is not None:
            s = max(s, self.src.media_s - (server_ms() - self.first_recv) / 1000.0)
        return s

    def _send_refined(self, seg, folder: Path) -> None:
        async def go():
            try:
                P_, C, n = await self.loop.run_in_executor(None, refined_points, folder, self.cfg.t2_points)
                info = {"segment": seg.index, "frame_range": [min(seg.new_ids), max(seg.new_ids)], "n_frames": len(seg.new_ids), "n_splats": n, "steps": seg.real["steps"],
                        "t2_latency_s": (seg.real["ready"] - seg.real["closed"]) / 1000.0}
                msg = P.pack(*P.encode_refined(info, P_, C))
                self.refined.append(msg)
                if self.options["result"]:
                    P_, C, _ = await self.loop.run_in_executor(None, refined_points, folder, REFINED_POINTS)
                    self.kept_refined.append((seg.index, P_.astype(np.float32), C))
                await self._send(msg)
            except Exception as exc:  # noqa: BLE001 - the segment is refined, only its picture is missing
                self.events.append({"t": server_ms(), "event": "refined_not_sent", "index": seg.index, "error": f"{type(exc).__name__}: {str(exc)[:200]}"})

        t = asyncio.create_task(go())
        self.refining.add(t)
        t.add_done_callback(self.refining.discard)

    def _on_call(self, what: str, index: int, t: float, res) -> None:
        if index >= PREVIEW_INDEX:  # an extra: a failed one says nothing about the map
            if what == "end" and res.status != "OK":
                self.loop.call_soon_threadsafe(self.events.append, {"t": t, "event": "preview_failed", "index": index - PREVIEW_INDEX, "status": res.status, "error": str(res.error)[:500]})
            return
        if what == "start":
            self.busy_since = t
            return
        if self.busy_since is not None:
            self.last_load = t - self.busy_since
        self.busy_since = None
        self.failed_calls = 0 if res.status == "OK" else self.failed_calls + 1
        if res.status != "OK":
            self.loop.call_soon_threadsafe(self.events.append, {"t": t, "event": "window_failed", "index": index, "status": res.status, "error": str(res.error)[:500]})

    def _on_update(self, st, update: int) -> None:
        rec, ready = st.windows[-1], server_ms()
        self.lane = load_report(st, 5)
        snap = map_snapshot(st, update, ready)
        if rec["status"] == "OK":
            due = self.src.end_since if rec.get("flush") else None
            self.loop.call_soon_threadsafe(self.log.update, update, rec["new_frames"], self.server.caller.last_start, ready,
                                           compute_parts(rec["telemetry"]["stages_s"], keyframe=False), (server_ms() - ready) / 1000.0, due)
        elif st.settings.window.preview:
            self._put_layer({})  # its keyframes will never be confirmed

        def put():
            self.snap = snap
            self.new_map.set()

        self.loop.call_soon_threadsafe(put)

    def _on_preview(self, st, rec: dict) -> None:
        self._put_layer(st.provisional, (rec["shown_frames"], self.server.caller.last_start, server_ms()))

    def _put_layer(self, layer: dict, stamps: Optional[tuple] = None) -> None:
        """``stamps`` = arguments of ``LatencyLog.preview``. Written in the same callback as the layer and before it: the sender may run
        between two callbacks, and a preview the log does not know yet loses its stamps and blocks the next one for 3 s (QA L-008 D2)."""
        self.preview_id += 1
        k = self.preview_id

        def put():
            if stamps:
                self.log.preview(k, *stamps)
            self.layer = (k, layer)
            self.new_preview.set()

        self.loop.call_soon_threadsafe(put)

    # ------------------------------------------------------------------ connection
    async def attach(self, ws: WebSocket, resumed: bool) -> None:
        old, self.ws = self.ws, ws
        if old is not None and old is not ws:
            old.abort()
        self.detached_at = None
        self.last_heard = server_ms()
        self.n_connections += 1
        self.enc.reset()  # the phone gets the whole map again: what was on the wire is unknown
        self.covered = -1
        self.shown.set()
        self.preview_shown.set()
        await ws.send(P.dumps({"type": "welcome", "protocol": PROTOCOL, "v": PROTOCOL_VERSION, "session_id": self.rec.session_id, "resume": self.token,
                               "resumed": resumed, "next_seq": self.src.next_seq, "t_server": server_ms(), "method": self.cfg.method,
                               "preset": self.settings.preset, "window": self.settings.window.window, "stride": self.settings.window.stride,
                               "options": self.options, "settings": self.server.describe(self.settings, self.options["refine"], self.options["compare"]), "source": self.source, "pace": self.pace, "max_ahead": self.cfg.max_ahead, "ends_in_s": self.server.left_s(),
                               "resume_timeout_s": self.cfg.resume_timeout_s, "max_session_s": self.cfg.max_session_s}))
        if self.snap is not None:
            self.new_map.set()
        if self.layer is not None:
            self.new_preview.set()
        for msg in list(self.refined):
            await self._send(msg, ws)

    def detach(self, ws: WebSocket) -> None:
        if self.ws is ws:
            self.ws = None
            self.detached_at = server_ms()
            self.events.append({"t": self.detached_at, "event": "disconnected"})

    async def _send(self, msg, ws: Optional[WebSocket] = None) -> bool:
        ws = ws or self.ws
        if ws is None:
            return False
        try:
            await asyncio.wait_for(ws.send(msg), 20.0)  # a phone that stopped reading must not hold a task for ever
            return True
        except (WsClosed, asyncio.TimeoutError):
            ws.abort()
            self.detach(ws)
            return False

    async def on_text(self, m: dict, t: float) -> None:
        k = m["type"]
        if k == "ping":
            await self._send(P.dumps({"type": "pong", "t0": P.num(m, "t0"), "t1": t, "t2": server_ms()}))
        elif k == "clock":
            samples = m.get("samples") or []
            if not isinstance(samples, list):
                raise P.ProtocolError("clock.samples: not a list")
            for s in samples[: min(64, MAX_CLOCK_SAMPLES - len(self.clock.samples))]:
                self.clock.add(*P._nums(s, 4, "clock.samples"))
        elif k == "shown":
            if self.log.shown(int(P.num(m, "map_id", 0)), P.num(m, "t_recv", 0), P.num(m, "t_shown", 0)):
                self.shown.set()
        elif k == "preview_shown":
            if self.log.preview_shown(int(P.num(m, "preview_id", 0)), P.num(m, "t_recv", 0), P.num(m, "t_shown", 0)):
                self.preview_shown.set()
        elif k == "start":
            t0 = [P.num(m, x, 0, P.MAX_PHONE_MS) for x in ("t_tap", "t_camera", "t_welcome")]
            if t0 == sorted(t0):
                self.log.phone = dict(zip(("t_tap", "t_camera", "t_welcome"), t0))
        elif k == "stop":
            self.stopped_by = "phone"
            last = m.get("last_seq")
            self.src.finish(None if last is None else int(P.num(m, "last_seq", -1, P.MAX_SEQ)), t)
        elif k == "cancel":  # L-010: no result wanted. A model call that is running is finished, nothing new is started
            self.cancelled, self.stopped_by = True, "cancel"
            self.src.discard()
        # unknown types: ignored (a newer phone page may send more)

    async def on_binary(self, data: bytes, t: float) -> None:
        h, payload = P.unpack(data)
        f = P.parse_frame(h, payload)
        n = len(data)
        self.phone_dropped = max(self.phone_dropped, f.dropped)
        self.bytes_in += n
        self.last_frame = t
        verdict = self.src.push(f, t)
        if verdict == "ok":
            self.first_recv = self.first_recv or t
            self.log.frame(f.seq, f.t_capture, f.t_send, t, n)
        await self._send(P.dumps({"type": "ack", "seq": f.seq, "t_recv": t, "result": verdict, "backlog": self.src.backlog}))

    # ------------------------------------------------------------------ background tasks
    async def _ticker(self) -> None:
        k = 0
        while True:
            await asyncio.sleep(0.05)
            now = server_ms()
            self.src.tick(now)
            if self.detached_at is not None and not self.src.closed and now - self.detached_at > self.cfg.resume_timeout_s * 1000:
                self.stopped_by = "resume_timeout"
                self.src.finish(None, now)
            if self.ws is not None and now - self.last_heard > self.cfg.idle_timeout_s * 1000:
                self.ws.abort()  # the phone is gone without closing (it pings every 2 s): its reader ends and detaches
            k += 1
            why = None if self.src.closed or self.stopped_by else self._over_limit(now, k)
            if why:
                self.stopped_by = why
                self.events.append({"t": now, "event": why})
                self.src.finish(None, now)
            if k % 20 == 0:
                await self._send(P.dumps(self.status(now)))

    def _over_limit(self, now: float, k: int) -> Optional[str]:
        c, s = self.cfg, self.src.stats
        if c.max_session_s and now - self.t_start > c.max_session_s * 1000:
            return "limit_time"
        if c.max_frames and s["received"] >= c.max_frames:
            return "limit_frames"
        if c.max_session_bytes and self.bytes_in >= c.max_session_bytes:
            return "limit_bytes"
        if c.no_frame_timeout_s and now - self.last_frame > c.no_frame_timeout_s * 1000:
            return "no_frames"
        if c.min_free_bytes and k % 40 == 1 and shutil.disk_usage(self.rec.dir).free < c.min_free_bytes:
            return "limit_disk"
        return None

    def status(self, now: float) -> dict:
        s = self.src.stats
        fps = (self.rec.hello.get("capture") or {}).get("fps") or 2
        done, of = self.sched.progress() if self.sched is not None else (0, 0)
        return {"type": "status", "late_cause": self._late_cause(now), "refined": done, "segments": of, "after": self.after or ("map" if self.src.closed else None), "after_step": self.step[0], "after_done": self.step[1], "load": self.lane.get("load"), "late_policy": self.settings.window.late_policy, "pace": self.pace, "taken": self.src.taken, "skipped_windows": self.lane.get("skipped_windows", 0),
                "behind_s": self.src.backlog / max(0.1, float(fps)), "t_server": now, "received": s["received"], "released": s["released"], "lost": s["lost"], "late": s["late"],
                "rejected": s["rejected"], "backlog": self.src.backlog, "busy_ms": None if self.busy_since is None else now - self.busy_since,
                "last_call_ms": self.last_load, "failed_calls": self.failed_calls,
                "tracking": "failed" if self.failed_calls >= 2 else (self.snap.tracking["state"] if self.snap else "waiting")}

    def _late_cause(self, now: float) -> Optional[str]:
        """Why the picture on the phone lags, if it does: ``link`` = the frames came late (or do not come), ``server`` = the windows cannot keep up."""
        if self.pace == "max":
            return None  # pictures that wait are the plan, nobody is late
        s, fps = self.src, (self.rec.hello.get("capture") or {}).get("fps") or 2
        if s.stats["received"] and not s.closed and now - self.last_frame > max(1500.0, 3000.0 / fps):
            return "link"  # nothing arrives
        if self.lane.get("load") is not None and self.lane["load"] >= 1.0:
            return "server"
        if now - s.stalled_at < 4000.0 or (s.backlog and now - s.stalled_at < 20_000.0):
            return "link"  # a burst after a stall, and until it is worked off
        return "server" if s.backlog / fps > 3 else None

    async def _map_sender(self) -> None:
        """Newest snapshot only, one message at a time: the next one leaves when the last was shown (or after 3 s)."""
        while True:
            await self.new_map.wait()
            self.new_map.clear()
            while self.ws is not None and self.snap is not None and self.covered < self.snap.update:
                try:
                    await asyncio.wait_for(self.shown.wait(), 3.0)
                except asyncio.TimeoutError:
                    pass
                s, ws = self.snap, self.ws
                if ws is None:
                    break
                t0 = server_ms()
                h, payload, complete = self.enc.encode(s)
                self.map_id += 1
                covers = s.update if complete else s.update - 1
                h.update(map_id=self.map_id, covers=covers, t_ready=s.t_ready, t_send=server_ms())
                msg = P.pack(h, payload)
                self.log.sent(self.map_id, covers, h["t_send"], h["n"], len(msg), (h["t_send"] - t0) / 1000.0)
                self.shown.clear()
                if not await self._send(msg, ws):
                    break
                if self.ws is ws and complete:
                    self.covered = s.update

    async def _preview_sender(self) -> None:
        """L-008: the newest provisional points, one message at a time; not those that a window has confirmed in the meantime."""
        while True:
            await self.new_preview.wait()
            self.new_preview.clear()
            try:
                await asyncio.wait_for(self.preview_shown.wait(), 3.0)
            except asyncio.TimeoutError:
                pass
            (k, layer), ws = self.layer, self.ws
            if ws is None or (layer and self.snap is not None and max(layer) <= self.snap.tracking["newest_frame"]):
                continue
            h, payload = P.encode_preview(layer)
            h.update(preview_id=k, t_send=server_ms())
            msg = P.pack(h, payload)
            self.log.preview_sent(k, h["t_send"], h["n"], len(msg))
            if layer:
                self.preview_shown.clear()
            await self._send(msg, ws)

    async def _finisher(self) -> None:
        await self.pipeline_done.wait()
        self.src.close()  # the pipeline may have died on its own
        for _ in range(100):  # let the last map reach the screen
            if self.cancelled or self.ws is None or self.snap is None or (self.covered >= self.snap.update and self.shown.is_set()):
                break
            await asyncio.sleep(0.05)
        if self.refining and not self.cancelled:
            await asyncio.wait(set(self.refining), timeout=20.0)
        extra = None
        if self.options["compare"] and not self.cancelled:
            self.after = "accuracy"
            try:
                extra = await self._accuracy()
            except Exception as exc:  # noqa: BLE001 - the session must end and its photos go
                traceback.print_exc()
                self.accuracy = {"schema": accuracy.SCHEMA, "status": "FAILED", "reference_stable": None, "why": type(exc).__name__}
        if self.fine and not self.cancelled:
            try:
                late = await self._fine()
                extra = late if late is not None else extra
            except Exception as exc:  # noqa: BLE001 - the same
                traceback.print_exc()
                self.final = self.final or {"status": "FAILED", "why": type(exc).__name__}
                if self.mesh_kind != "off":
                    self.mesh = self.mesh or {"mode": self.mesh_kind, "status": "FAILED", "why": type(exc).__name__}
        elif self.mesh_kind != "off" and not self.cancelled:
            self.after = "mesh"
            try:
                await self._mesh()
            except Exception as exc:  # noqa: BLE001 - the same
                traceback.print_exc()
                self.mesh = {"mode": self.mesh_kind, "status": "FAILED", "why": type(exc).__name__}
        self.after, self.step = "save", (None, None)
        self.taken_over = {}
        await self.loop.run_in_executor(None, self.server.clean_work)  # nothing below reads it
        try:
            result = await self.loop.run_in_executor(None, self.save)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            result = {"error": f"{type(exc).__name__}: {exc}"}
        lat = result.get("latency") or {}
        head = _clean({"type": "final", "session_id": self.rec.session_id, "error": self.error or result.get("error"), "stopped_by": self.stopped_by,
                                "n_frames": self.src.stats["released"], "n_keyframes": lat.get("n_keyframes"), "digest": result.get("digest"),
                                "total_ms": lat.get("total_ms"), "total_newest_frame_ms": lat.get("total_newest_frame_ms"), "legs_ms": lat.get("legs_ms"),
                                "lane": result.get("lane"), "accel": result.get("accel"), "first_points": lat.get("first_points"), "t2": (result.get("t2_segments") or {}).get("summary"),
                                "t2_t1_delay_ms": ((result.get("t2_segments") or {}).get("t1_delay_ms") or {}).get("windows"), "accuracy": self.accuracy,
                                **({"first_seen_ms": lat["first_seen_ms"]} if lat.get("first_seen_ms") else {}),
                                "server_ms": lat.get("server_newest_frame_ms"), "options": self.options, "input": result.get("input"), "keyframes": result.get("keyframes"), **self._extras()})
        if self.options["result"] and not self.cancelled:
            head["result"] = await self.loop.run_in_executor(None, self._result_files, head)
        final = P.dumps(head)
        self.over = True
        self.server.keep_final(self.token, final)  # a phone that lost the network just now asks for it (QA L-006 M2)
        await self._send(final)
        self.server.last_result = result
        self.server.results.put_nowait((self, result))  # whoever reads it deletes the photos: before anything below
        if extra is not None and not extra.done():
            await asyncio.wait({extra})  # it still holds the model: no new session before it is back
        self.derived_left = await self.loop.run_in_executor(None, self.server.clean_work)  # again: a call that was cut off may have written until now
        self.cleaned.set()
        await self.server.revive()
        self.server.session, self.server.last_used = None, time.time()
        self.done.set()
        for t in self.tasks[:-1]:
            t.cancel()

    def _result_files(self, final: dict) -> dict:
        """The files for the client, kept in memory -> their description, or {"id": None, "why"}."""
        try:
            s = self.settings
            numbers = {**{k: v for k, v in final.items() if k != "type"}, "engine": {"v": PROTOCOL_VERSION, "commit": self.server.commit, "method": self.cfg.method},
                       "settings": {"preset": s.preset, "window": s.window.window, "stride": s.window.stride, "preview": s.window.preview, "conf_min": s.map.conf_min, "min_views": s.map.min_views}}
            files = build(self.state, sorted(self.kept_refined, key=lambda r: r[0]), numbers, self.cfg.max_result_bytes, self.server.stand_in())
            n = sum(map(len, files.values()))
            if n > self.cfg.max_result_bytes:
                return {"id": None, "why": f"larger than {self.cfg.max_result_bytes / 2 ** 20:.0f} MiB"}
            d = self.server.files.put({**files, **self.mesh_files})
            self.mesh_files = {}
            self.loop.call_soon_threadsafe(self.loop.call_later, self.cfg.result_keep_s + 1.0, self.server.files.purge)
            return d
        except Exception as exc:  # noqa: BLE001 - the session itself went well
            traceback.print_exc()
            return {"id": None, "why": type(exc).__name__}

    def input(self) -> Optional[dict]:
        """How a film or a set of pictures was sent. None for a camera."""
        if self.source == "camera":
            return None
        end = self.snap.t_ready if self.snap is not None else None
        wall = None if end is None or self.first_recv is None else (end - self.first_recv) / 1000.0
        return {"source": self.source, "pace": self.pace, "media_s": self.src.media_s, "wall_s": wall, "speed_x": self.src.media_s / wall if wall else None,
                "definition": "media_s = first to last picture in the film's time; wall_s = first picture at the server to the last map; speed_x = media_s / wall_s"}

    def _extras(self) -> dict:
        """What only a client that asked for it finds in the numbers."""
        return {k: v for k, v in (("final", self.final), ("material", self.material), ("mesh", self.mesh)) if v}

    def _say(self, step: Optional[str], done: Optional[float]) -> None:
        self.step = (step, None if done is None else round(float(done), 3))

    async def _fine(self) -> Optional[asyncio.Future]:
        """L-012: calculation after the session (``live.final``) -> material -> point map and mesh in a process of their own. Sets ``final``, ``material``, ``mesh`` and the files.
        Returns the running job if the model did not come back."""
        cfg, st, o, c, job = self.cfg, self.state, self.options, self.server.caller, None
        root = Path(cfg.out) / "_work" / "fine"
        mesh_opts = remake.options({**o.get("mesh_options", {}), "print": self.mesh_kind == "print", **({"size_mm": o["mesh_mm"]} if "mesh_mm" in o else {})})

        def fail(why):
            if o.get("final") and self.final is None:
                self.final = {"status": "FAILED", "why": why}
            if o.get("material") and self.material is None:
                self.material = {"status": "FAILED", "why": why}
            if self.mesh_kind != "off":
                self.mesh = {"mode": self.mesh_kind, "status": "FAILED", "why": why}

        if st is None or self.error or self.server.stopping:
            return fail("the server stops" if self.server.stopping else "no live result")
        the_set = None
        if o.get("final"):
            self.after = "final"

            class Stop(Exception):
                pass

            def tell(step, x):
                if self.cancelled or self.server.stopping:
                    raise Stop
                self._say(step, x)

            def work():
                return final.run(st, c, cfg.final_frames, limit_s=0.8 * cfg.final_timeout_s, tell=tell, reference_stable=(self.accuracy or {}).get("reference_stable"), given=self.taken_over.get("first"))

            timeout, c.timeout_s = c.timeout_s, min(c.timeout_s, cfg.final_timeout_s)
            job = asyncio.ensure_future(self.loop.run_in_executor(None, work))
            end = server_ms() + 1000.0 * cfg.final_timeout_s
            while not job.done() and server_ms() < end and not self.server.stopping:
                await asyncio.wait({job}, timeout=0.25)
            if not job.done():
                why = "the server stops" if self.server.stopping else f"longer than {cfg.final_timeout_s:.0f} s"
                if c.resident is not None:
                    await self.loop.run_in_executor(None, c.resident.stop, True)
                await asyncio.wait({job}, timeout=10.0)
                job.add_done_callback(lambda t: t.cancelled() or t.exception())
                self.final = {"status": "FAILED", "why": why}
            elif isinstance(job.exception(), (Stop, final.FinalError)):
                self.final = {"status": "FAILED", "why": str(job.exception()) or ("cancelled" if self.cancelled else "the server stops")}
            elif job.exception() is not None:
                traceback.print_exception(job.exception())
                self.final = {"status": "FAILED", "why": type(job.exception()).__name__}
            else:
                the_set, self.final = job.result()
                self.final = _clean(self.final)
            c.timeout_s = timeout
            self.taken_over = {}
            if self.cancelled or self.server.stopping:
                fail("cancelled" if self.cancelled else "the server stops")
                return job
        self.after = "material"
        self._say(None, None)

        def pack():
            d = the_set if the_set is not None else final.live_only(st)
            shutil.rmtree(root, ignore_errors=True)
            root.mkdir(parents=True)
            image = {p.frame_id: p.image for p in st.keyframes}
            b, info = material.write(d, image, st.intrinsics, self.final, self.server.stand_in(), cfg.max_material_bytes)
            (root / material.NAME).write_bytes(b)
            st.depth = {}
            return b, info

        try:
            b, info = await self.loop.run_in_executor(None, pack)
        except (final.FinalError, material.MaterialError) as exc:
            fail(str(exc))
            return job
        if o.get("material"):
            self.material = {"status": "OK", "file": material.NAME, **info}
            self.mesh_files[material.NAME] = b
        self.after = "mesh"
        t0 = server_ms()
        try:
            got, why, info = await self.server.run_remake(root, mesh_opts, lambda: self.cancelled or self.server.stopping, self._say, mesh_=self.mesh_kind != "off", points=bool(o.get("final")), prio=0)
        finally:
            await self.loop.run_in_executor(None, lambda: shutil.rmtree(root, ignore_errors=True))
        self.mesh_files.update(got)
        if o.get("final") and "map_final.ply" not in got and self.final["status"] == "OK":
            self.final["points"] = {"status": "FAILED", "why": why.get("points") or why.get("all")}
        if self.mesh_kind != "off":
            say = {"mode": self.mesh_kind, "seconds": round((server_ms() - t0) / 1000.0, 1)}
            self.mesh = {**say, "status": "OK", **mesh_summary(got)} if "mesh.json" in got else {**say, "status": "FAILED", "why": why.get("mesh") or why.get("material") or why.get("all")}
        return job

    async def _mesh(self) -> None:
        """L-011: sets ``self.mesh`` and ``self.mesh_files``. In a process of its own that is ended after ``mesh_timeout_s`` or when the server stops; its folder is deleted here."""
        mode, st, cfg, t0 = self.mesh_kind, self.state, self.cfg, server_ms()
        say = lambda **k: setattr(self, "mesh", {"mode": mode, **k, "seconds": round((server_ms() - t0) / 1000.0, 1)})  # noqa: E731
        if st is None or self.error or self.server.stopping:
            return say(status="FAILED", why="the server stops" if self.server.stopping else "no live result")
        d = Path(cfg.out) / "_work" / "mesh"
        limit = cfg.mesh_timeout_s

        def prepare():
            shutil.rmtree(d, ignore_errors=True)
            d.mkdir(parents=True)
            np.savez(d / "in.npz", **mesh.collect(st))
            st.depth = {}
            (d / "job.json").write_text(json.dumps({"mode": mode, "size_mm": self.options["mesh_mm"], "wall_mm": mesh.WALL_MM, "limit_s": max(1.0, 0.8 * limit), "max_bytes": cfg.max_mesh_bytes,
                                                    "stand_in": self.server.stand_in()}))

        proc = None
        try:
            try:
                await self.loop.run_in_executor(None, prepare)
            except mesh.MeshError as exc:
                return say(status="FAILED", why=str(exc))
            env = {**{k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "LD_LIBRARY_PATH", "VIRTUAL_ENV")}, "PYTHONPATH": str(REPO), "OPENBLAS_NUM_THREADS": "2", "OMP_NUM_THREADS": "2"}
            proc = await asyncio.create_subprocess_exec(sys.executable, "-m", "live.mesh_files", str(d), cwd=str(REPO), env=env, stdin=asyncio.subprocess.DEVNULL,
                                                        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
            job = asyncio.ensure_future(proc.communicate())
            while not job.done() and server_ms() - t0 < 1000.0 * limit and not self.server.stopping and not self.cancelled:
                await asyncio.wait({job}, timeout=0.25)
            if not job.done():
                proc.kill()
                await job
                return say(status="FAILED", why="cancelled" if self.cancelled else "the server stops" if self.server.stopping else f"longer than {limit:.0f} s")
            if (d / "failed.json").is_file():
                return say(status="FAILED", why=json.loads((d / "failed.json").read_text())["why"])
            if proc.returncode:
                print("[mesh] " + job.result()[1].decode("utf-8", "replace")[-1500:], file=sys.stderr, flush=True)
                return say(status="FAILED", why=f"the mesh process ended with code {proc.returncode}")
            order = lambda p: (p.name != "mesh.json", p.name)  # noqa: E731
            self.mesh_files = await self.loop.run_in_executor(None, lambda: {p.name: p.read_bytes() for p in sorted((d / "out").iterdir(), key=order)})
            info = json.loads(self.mesh_files["mesh.json"])
            part = lambda i: None if i is None else {k: i.get(k) for k in ("status", "why", "watertight", "triangles", "mm_per_model_unit", "wall_mm") if k in i}  # noqa: E731
            say(status="OK", surface=part(info["surface"]), print=part(info["print"]), size_mm=info["size_mm"], bytes=sum(map(len, self.mesh_files.values())), left_out=info["left_out"])
        finally:
            if proc is not None and proc.returncode is None:
                proc.kill()
            await self.loop.run_in_executor(None, lambda: shutil.rmtree(d, ignore_errors=True))

    async def _accuracy(self) -> Optional[asyncio.Future]:
        """Sets ``self.accuracy``. Bounded: a call that takes too long loses its process. Returns the running job if even that did not end it."""
        c, none = self.server.caller, {"schema": accuracy.SCHEMA, "status": "SKIPPED", "reference_stable": None}
        if self.server.stopping or self.error or self.state is None:
            self.accuracy = {**none, "why": "the server stops" if self.server.stopping else "no live result"}
            return None
        limit, timeout = self.cfg.accuracy_timeout_s, c.timeout_s
        c.frame_grid_max = final.GRID if self.options.get("final") else self._grid()  # the coarse mesh does not use the batch call, live.final does
        c.timeout_s = min(timeout, limit)
        job = asyncio.ensure_future(self.loop.run_in_executor(None, accuracy.compare, self.state, c, self.cfg.accuracy_frames, limit, self.taken_over if self.options.get("final") else None))
        end = server_ms() + 1000.0 * limit
        while not job.done() and server_ms() < end and not self.server.stopping:
            await asyncio.wait({job}, timeout=0.25)
        if not job.done():
            why = "the server stops" if self.server.stopping else f"longer than {limit:.0f} s"
            self.accuracy = {**none, "why": why}
            if c.resident is not None:
                await self.loop.run_in_executor(None, c.resident.stop, True)
            await asyncio.wait({job}, timeout=10.0)
            job.add_done_callback(lambda t: t.cancelled() or t.exception())
        elif job.exception() is not None:
            self.accuracy = {**none, "status": "FAILED", "why": f"{type(job.exception()).__name__}: {str(job.exception())[:200]}"}
        else:
            self.accuracy = _clean(job.result())
        c.timeout_s = timeout
        return job

    def save(self) -> dict:
        st, cfg = self.state, self.cfg
        folder = self.rec.finalize()
        lat = self.log.result()
        if self.pace == "max":
            lat = self.log.without_live(lat)
        digest = run_digest(st) if st is not None else None
        res = _clean({
            "schema": SCHEMA, "session_id": self.rec.session_id, "session_dir": str(self.rec.dir), "stopped_by": self.stopped_by, "error": self.error,
            "device": self.rec.hello.get("device"), "capture": self.rec.hello.get("capture"),
            "method": {"code": cfg.method, "runner": cfg.runner, "device": cfg.device},
            "settings": self.settings.as_dict(), "options": self.options, "input": self.input(), "keyframes": None if st is None else keyframe_report(st),
            "source": self.src.describe(), "phone_dropped": self.phone_dropped, "n_connections": self.n_connections, "connection": self.greeted,
            "latency": lat, "events": self.events, "digest": digest,
            "t2_segments": None if st is None or st.scheduler is None else {**st.scheduler.report(st.stream_end),
                                                                            "t1_delay_ms": t2_delay(self.log.updates, self.log.frames, self.sched.spans, self.log.previews)},
            **({"accuracy": self.accuracy} if self.accuracy else {}), **self._extras(),
            "lane": None if st is None else load_report(st), "accel": None if st is None else accel_report(self.settings.window.accel, st.windows, self.server.caller.accel_off),
            "server_virtual_clock": None if st is None else st.telemetry.summary(st.stream_end),
            "windows": [] if st is None else st.windows,
            **({"previews": st.previews, "preview_quality": quality(st)} if st is not None and self.settings.window.preview else {}),
            "timing_dependent": ["latency", "server_virtual_clock", "events", "source.lost / late (which frames were released)"],
            "deterministic_given_released_frames": ["digest"] if self.settings.window.late_policy == "wait" else [],
        })
        if folder is None:
            return res
        net = folder / "net"
        (net / "latency.json").write_text(json.dumps(res, indent=1, ensure_ascii=False), encoding="utf-8")
        c = self.server.caller
        (net / "run.json").write_text(json.dumps(_clean({
            "schema": SCHEMA, "digest": digest, "settings": self.settings.as_dict(),
            "method": {"code": cfg.method, "runner": cfg.runner, "device": cfg.device, "weights": cfg.weights,
                       "truth": str(Path(cfg.truth).resolve()) if cfg.truth else None, "frame_grid_max": c.frame_grid_max}}), indent=1), encoding="utf-8")
        (net / "clock.json").write_text(json.dumps({"columns": ["t0_phone", "t1_server", "t2_server", "t3_phone"], "samples": self.clock.samples}), encoding="utf-8")
        if st is not None and st.gmap is not None:
            ex = st.gmap.export()
            np.savez_compressed(net / "map_final.npz", points=ex["points"].astype(np.float32), colors=ex["colors"], conf=ex["conf"].astype(np.float32),
                                n_views=ex["n_views"])
        return res


class LiveServer:
    def __init__(self, cfg: ServerConfig):
        self.cfg = cfg
        self.caller: Optional[ObservedCaller] = None
        self.ready = asyncio.Event()
        self.load_error: Optional[str] = None
        self.session: Optional[LiveSession] = None
        self.last_result: Optional[dict] = None
        self._srv = None
        self.port = 0
        self._conns: set = set()
        self._n_tcp = self._n_pending = 0
        self._pending: dict = {}  # address -> connections without a valid hello
        self.guard = AuthGuard(cfg.auth_fails)
        self.headers = HEADERS
        if cfg.connect:
            self.headers = self.headers.replace("connect-src 'self'", "connect-src 'self' " + " ".join(cfg.connect))
        if cfg.framed_by:
            self.headers = self.headers.replace("Content-Security-Policy: ", f"Content-Security-Policy: frame-ancestors {cfg.framed_by}; ")
        self.instance = secrets.token_hex(4)  # /healthz: is this public address really this server?
        self.finals: dict = {}  # resume key -> final message of a finished session
        self.results: asyncio.Queue = asyncio.Queue()  # (session, result) of every finished session
        self.closing = False  # True: no new sessions
        self.stopping = False  # True: end the running session quickly, without the extra work after it
        self.refiner_error: Optional[str] = None
        self.refiner = None
        self.commit = cfg.commit or code_version()
        self.started_at = cfg.started_at or time.time()
        self.last_used = time.time()  # end of the last session. Asking for the state or for a page is not using the server
        self.ends_at: Optional[float] = None  # unix time, set by whoever ends the server (live.net.serve)
        self.files = Results(cfg.result_keep_s, cfg.keep_results, cfg.result_part_bytes)
        self.remade: Optional[dict] = None  # the newest POST /api/remake
        self.counts = {"refused_tcp": 0, "refused_pending": 0, "auth_failed": 0, "auth_blocked": 0}

    # ------------------------------------------------------------------ L-010: what a session may choose, what the server says about itself
    def _refines(self) -> bool:
        return self.refiner is not None and self.refiner.alive

    def choose(self, hello: dict) -> dict:
        """``hello.options`` within what this server was started with -> {settings, options}; ``OptionError`` for anything else. Without options: the server's own settings."""
        c, o = self.cfg, hello.get("options") or {}
        own, name = c.settings.preset, o.get("preset")
        s = c.settings if name in (None, own) else c.presets.get(name)
        if s is None:
            raise P.OptionError("preset", "options.preset: this server does not offer it", self.preset_names())
        for k, there in (("refine", self._refines()), ("compare", c.accuracy)):
            if o.get(k) and not there:
                raise P.OptionError(k, f"options.{k}: this server was started without it", (False,))
        for k in ("final", "material", "mesh_options"):
            if o.get(k) and not c.fine:
                raise P.OptionError(k, f"options.{k}: this server was started without it", () if k == "mesh_options" else (False,))
            if (o.get(k) or k in o and k == "mesh_options") and o.get("result") is False:
                raise P.OptionError(k, f"options.{k}: needs options.result", () if k == "mesh_options" else (False,))
        kind = o.get("mesh", "off")
        if "mesh_options" in o and kind == "off":
            raise P.OptionError("mesh_options", "options.mesh_options: needs options.mesh", ())
        if kind != "off" and (not c.mesh or o.get("result") is False):
            raise P.OptionError("mesh", "options.mesh: " + ("needs options.result" if c.mesh else "this server was started without it"), ("off",))
        if hello["capture"].get("source", "camera") != "camera" and s.window.late_policy != "wait":  # a film is calculated completely, however long it takes
            s = replace(s, window=replace(s.window, late_policy="wait"))
        return {"settings": s, "options": {"preset": s.preset, "refine": bool(o.get("refine", c.t2 and self._refines())), "compare": bool(o.get("compare", c.accuracy)),
                                           "result": bool(o.get("result", kind != "off" or bool(o.get("final")) or bool(o.get("material")))),
                                           **{k: True for k in ("final", "material") if o.get(k)}, **({"mesh_options": o["mesh_options"]} if "mesh_options" in o else {}),
                                           **({"mesh": kind, "mesh_mm": float(o.get("mesh_mm", mesh.SIZE_MM))} if kind != "off" else {})}}

    def preset_names(self) -> list:
        own = self.cfg.settings.preset
        return [own] + [k for k in self.cfg.presets if k != own]

    def stand_in(self) -> bool:
        return self.cfg.method.startswith("SYN-")

    def has_app(self) -> bool:
        return (Path(self.cfg.app_dir) / "index.html").is_file()

    def describe(self, s: Settings, t2: bool, accuracy_: bool) -> dict:
        w = s.window
        return {"preset": s.preset, "window": w.window, "stride": w.stride, "t2": t2, "preview": w.preview, "accuracy": accuracy_, "conf_min": s.map.conf_min, "min_views": s.map.min_views}

    def left_s(self) -> Optional[float]:
        return None if self.ends_at is None else max(0.0, self.ends_at - time.time())

    def about(self) -> dict:
        """``GET /api/server``."""
        c, s, now = self.cfg, self.session, time.time()
        up = max(0.0, now - self.started_at)
        state = "error" if self.load_error else "closing" if self.closing else "preparing" if not self.ready.is_set() else "ready" if s is None else "preparing" if s.over else "busy"
        return _clean({
            "v": PROTOCOL_VERSION, "accepts": list(ACCEPTED_VERSIONS), "commit": self.commit, "instance": self.instance, "state": state, "error": self.load_error,
            "now": now, "started_at": self.started_at, "up_s": up, "ends_at": self.ends_at, "left_s": self.left_s(), "idle_s": 0.0 if s is not None else now - self.last_used,
            "price_per_h": c.price_per_h, "spent_usd": None if c.price_per_h is None else c.price_per_h * up / 3600.0, "spent_is": "estimate: price x time since the start, not the bill",
            "method": c.method, "stand_in": self.stand_in(), "uploads": c.uploads, "gpu_switch": c.switch is not None, "settings": self.describe(c.settings, self._refines(), c.accuracy),
            "choices": {"preset": {k: {"window": x.window.window, "stride": x.window.stride} for k, x in ((k, c.presets.get(k, c.settings) if k != c.settings.preset else c.settings) for k in self.preset_names())},
                        "refine": [False, True] if self._refines() else [False], "compare": [False, True] if c.accuracy else [False], "result": [False, True], "mesh": list(P.MESHES) if c.mesh else ["off"],
                        "final": [False, True] if c.fine else [False], "material": [False, True] if c.fine else [False],
                        "mesh_options": {"quality": list(remake.QUALITIES), "clean": list(remake.cl.LEVELS), "texture": list(remake.TEXTURES), "flat": [True, False], "defaults": remake.DEFAULTS, "later": list(remake.LATER)} if c.fine else None,
                        "source": {"camera": ["real"], "video": list(P.PACES), "images": ["max"]}},
            "limits": {"session_s": c.max_session_s, "frames": c.max_frames, "session_bytes": c.max_session_bytes, "message_bytes": c.max_message_bytes, "result_bytes": c.max_result_bytes, "mesh_bytes": c.max_mesh_bytes, "mesh_s": c.mesh_timeout_s, "mesh_mm": list(mesh.SIZE_RANGE),
                       "final_s": c.final_timeout_s, "remake_s": c.remake_timeout_s, "material_bytes": c.max_material_bytes, "remake_bytes": c.max_remake_bytes},
            "remake": None if self.remade is None or self.remade["state"] != "running" else {k: self.remade[k] for k in ("step", "done")},
            "session": None if s is None else {"running_s": (server_ms() - s.t_start) / 1000.0, "received": s.src.stats["received"], "taken": s.src.taken, "stopped": s.src.closed or s.stopped_by is not None,
                                               "after": s.after, "preset": s.settings.preset, "source": s.source}})

    def keep_final(self, token: str, msg: str) -> None:
        self.finals[token] = msg
        while len(self.finals) > self.cfg.keep_finals:
            self.finals.pop(next(iter(self.finals)))

    def clean_work(self) -> int:
        """Deletes what a session leaves in the work folder: staged pictures, outputs of the calls, refined segments (QA L-009 F2). Only between
        sessions. -> number of files that are still there, without the workers' logs."""
        root = Path(self.cfg.out) / "_work"
        for p in list(root.iterdir()) if root.is_dir() else []:
            if p.is_dir() and not p.is_symlink():
                shutil.rmtree(p, ignore_errors=True)
            elif p.suffix not in WORK_LOGS:
                p.unlink(missing_ok=True)
        return sum((p.is_file() or p.is_symlink()) and p.suffix not in WORK_LOGS for p in root.rglob("*"))

    async def run_remake(self, d: Path, opts: dict, stop, tell, mesh_: bool = True, points: bool = False, prio: int = 10) -> tuple:
        """``live.remake --job`` on ``d``/material.pwm in a process of its own -> (files, {part: why it failed}, seconds). Ended at ``remake_timeout_s`` or when ``stop()``. The folder is the caller's to delete."""
        c, loop, t0 = self.cfg, asyncio.get_running_loop(), server_ms()
        (d / "job.json").write_text(json.dumps({"options": opts, "limit_s": max(1.0, 0.85 * c.remake_timeout_s), "max_bytes": c.max_remake_bytes, "mesh": mesh_, "points": points}))
        env = {**{k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "LD_LIBRARY_PATH", "VIRTUAL_ENV")}, "PYTHONPATH": str(REPO), "OPENBLAS_NUM_THREADS": "4", "OMP_NUM_THREADS": "4"}
        proc = await asyncio.create_subprocess_exec(sys.executable, "-m", "live.remake", "--job", str(d), cwd=str(REPO), env=env, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                                                    stderr=asyncio.subprocess.PIPE, **({"preexec_fn": lambda: os.nice(prio)} if prio else {}))
        job = asyncio.ensure_future(proc.communicate())
        why: dict = {}
        try:
            while not job.done() and server_ms() - t0 < 1000.0 * c.remake_timeout_s and not stop():
                await asyncio.wait({job}, timeout=0.25)
                try:
                    p = json.loads((d / "progress.json").read_text())
                    tell(p["step"], p["done"])
                except (OSError, ValueError, KeyError):
                    pass
            if not job.done():
                why["all"] = "cancelled" if stop() else f"longer than {c.remake_timeout_s:.0f} s"
                proc.kill()
                await job
            elif proc.returncode:
                print("[remake] " + job.result()[1].decode("utf-8", "replace")[-1500:], file=sys.stderr, flush=True)
                why["all"] = f"the mesh process ended with code {proc.returncode}"
        finally:
            if proc.returncode is None:
                proc.kill()

        def collect():
            for p in d.glob("failed_*.json"):
                why[p.stem[7:]] = json.loads(p.read_text())["why"]
            order = lambda p: (p.name != "mesh.json", p.name)  # noqa: E731
            return {} if "all" in why or not (d / "out").is_dir() else {p.name: p.read_bytes() for p in sorted((d / "out").iterdir(), key=order)}

        return await loop.run_in_executor(None, collect), why, round((server_ms() - t0) / 1000.0, 1)

    async def start(self) -> int:
        c = self.cfg
        Path(c.out).mkdir(parents=True, exist_ok=True)
        shutil.rmtree(Path(c.out) / "_remake", ignore_errors=True)
        ctx = None
        if c.cert:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(c.cert, c.key)
        self._srv = await asyncio.start_server(self._client, c.host, c.port, ssl=ctx, limit=2 ** 16)
        self.port = self._srv.sockets[0].getsockname()[1]
        self._loader = asyncio.create_task(self._load())
        return self.port

    async def _load(self) -> None:
        c = self.cfg
        s = c.settings
        try:
            self.caller = ObservedCaller(c.method, Path(c.out) / "_work", truth=c.truth, runner=c.runner, device=c.device,
                                         frame_points_max=s.window.frame_points_max, timeout_s=c.call_timeout_s, weights=c.weights,
                                         load_timeout_s=c.load_timeout_s, input_long_side=s.window.input_long_side,
                                         frame_grid_max=GRID_POINTS_PER_FRAME if s.map.align == "points" else 0)
            await asyncio.get_running_loop().run_in_executor(None, self.caller.open, c.warmup_size)
            await asyncio.get_running_loop().run_in_executor(None, self.caller.warm, s.window, c.warmup_size)
            if c.t2:  # an extra: without it the live map still works
                try:
                    await asyncio.get_running_loop().run_in_executor(None, self._start_refiner)
                except Exception as exc:  # noqa: BLE001
                    self.refiner_error = f"{type(exc).__name__}: {str(exc)[:300]}"
                    print(f"[server] T2 is off: {self.refiner_error}", file=sys.stderr, flush=True)
            self.ready.set()
        except Exception as exc:  # noqa: BLE001 - shown on the page
            self.load_error = f"{type(exc).__name__}: {exc}"
            print(f"[server] model load failed: {self.load_error}", file=sys.stderr, flush=True)

    def _start_refiner(self) -> None:
        from live.refiner import RefineWorker
        from live.window import REPO
        from recon.eval.run_all import python_for_env

        env = dict(os.environ, PYTHONPATH=str(REPO) + os.pathsep + os.environ.get("PYTHONPATH", ""), PYTHONUNBUFFERED="1")
        kw = {"model": self.cfg.t2_model, "stub_sleep": True} if self.cfg.t2_model else {}
        w = RefineWorker(self.cfg.device, python_for_env("ff"), env, Path(self.cfg.out) / "_work" / "refine_worker.log", self.cfg.t2_backend,
                         load_timeout_s=self.cfg.load_timeout_s, **kw)  # how long a piece may take: BudgetScheduler
        w.start()
        self.refiner = w

    async def revive(self) -> None:
        """Between two sessions: start a worker process again that died or was stopped."""
        for w in (self.caller and self.caller.resident, self.refiner):
            if w is not None and not w.alive and not self.stopping:
                try:
                    await asyncio.get_running_loop().run_in_executor(None, w.start)
                except Exception as exc:  # noqa: BLE001 - the model: the next call tries again; T2: stays off
                    print(f"[server] worker not restarted: {type(exc).__name__}: {str(exc)[:300]}", file=sys.stderr, flush=True)

    async def stop(self) -> None:
        self.closing = self.stopping = True
        self._srv.close()
        s = self.session
        if s is not None:
            s.stopped_by = s.stopped_by or "server"
            s.src.close()
            await asyncio.wait_for(s.done.wait(), 300)
        for ws in list(self._conns):
            await ws.close(1001, "server stops")
        if self.remade is not None and self.remade["task"] is not None:
            await asyncio.wait({self.remade["task"]}, timeout=20.0)
        if not self.ready.is_set() and self.caller is not None and self.caller.resident is not None:  # still loading: do not wait for it
            await asyncio.get_running_loop().run_in_executor(None, self.caller.resident.stop, True)
        await asyncio.gather(self._loader, return_exceptions=True)
        if self.caller is not None:
            await asyncio.get_running_loop().run_in_executor(None, self.caller.close)
        if self.refiner is not None:
            self.refiner.stop(kill=True)  # it has nothing to save, and one that hangs would hold up the end

    # ------------------------------------------------------------------ HTTP
    async def _client(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        if self._n_tcp >= self.cfg.max_connections:
            self.counts["refused_tcp"] += 1
            w.transport.abort()
            return
        self._n_tcp += 1
        try:
            await self._serve_client(r, w)
        finally:
            self._n_tcp -= 1

    async def _serve_client(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        try:
            head = (await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), self.cfg.hello_timeout_s)).decode("latin-1").split("\r\n")
            parts = head[0].split(" ")
            hdr = parse_headers(head[1:])
            path = parts[1].split("?")[0] if len(parts) == 3 else ""
            who = (w.get_extra_info("peername") or ("?",))[0]
            who = (who if self.cfg.shared_address else hdr.get("cf-connecting-ip", who))[:64]
            origin = hdr.get("origin")
            w.cors = f"Access-Control-Allow-Origin: {origin}\r\nVary: Origin\r\n" if origin and origin in self.cfg.origins else ""
            if path == "/ws":
                up = upgrade_response(hdr)
                if up is None or parts[0] != "GET":
                    return await self._http(w, 400, b"websocket upgrade expected", "text/plain")
                w.write(up)
                await w.drain()
                return await self._ws(WebSocket(r, w, client=False, max_size=self.cfg.max_hello_bytes), who)
            if parts[0] == "OPTIONS" and w.cors:  # the browser asks before a page of another address may send the key along
                w.cors += f"Access-Control-Allow-Methods: {'GET, POST, DELETE' if path.startswith('/api/remake') else 'GET'}\r\nAccess-Control-Allow-Headers: authorization{', content-type' if path.startswith('/api/remake') else ''}\r\nAccess-Control-Max-Age: 600\r\n"
                return await self._http(w, 200, b"", "text/plain")
            if path.startswith("/api/"):
                return await self._api(w, parts[0], path, parts[1].partition("?")[2], hdr, who, r)
            if parts[0] not in ("GET", "HEAD"):
                return await self._http(w, 405, b"", "text/plain")
            if path == "/healthz":
                body = json.dumps({"ready": self.ready.is_set(), "busy": self.session is not None, "error": self.load_error is not None, "v": PROTOCOL_VERSION,
                                   "needs_key": bool(self.cfg.token), "closing": self.closing, "instance": self.instance, **({"space": self.cfg.space} if self.cfg.space else {})}).encode()
                return await self._http(w, 200, body, "application/json", parts[0] == "HEAD")
            if self.cfg.root_to_app and self.has_app() and path in ("/", "/index.html"):  # the browser keeps what is behind '#'
                return await self._moved(w)
            if path in STATIC:
                name, ctype = STATIC[path]
                return await self._http(w, 200, (WEB / name).read_bytes(), ctype, parts[0] == "HEAD")
            if self.has_app() and (path == "/app" or path.startswith("/app/")):
                return await self._app_file(w, path, parts[0] == "HEAD")
            await self._http(w, 404, b"not found", "text/plain")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, ConnectionError, OSError):
            w.close()

    async def _moved(self, w) -> None:
        w.write(f"HTTP/1.1 302 Found\r\nLocation: /app/\r\nContent-Length: 0\r\nConnection: close\r\n{self.headers}\r\n".encode())
        await w.drain()
        w.close()

    async def _app_file(self, w, path: str, head_only: bool) -> None:
        """Files directly in ``app_dir``, by name: no sub-folders, no other types."""
        name = path[5:] or "index.html"
        if path == "/app":  # the relative addresses of the page need the slash
            return await self._moved(w)
        f = Path(self.cfg.app_dir) / name
        kind = APP_TYPES.get(f.suffix)
        if "/" in name or "\\" in name or name.startswith(".") or kind is None or f.is_symlink() or not f.is_file():
            return await self._http(w, 404, b"not found", "text/plain")
        await self._http(w, 200, f.read_bytes(), kind, head_only)

    async def _api(self, w, verb: str, path: str, query: str, hdr: dict, who: str, r=None) -> None:
        """``GET /api/server``, ``GET /api/results/<id>/[<name>[?part=k]]``. Key: ``Authorization: Bearer <key>``; wrong ones count as in the hello."""

        async def say(code: int, o: dict):
            await self._http(w, code, json.dumps(o, ensure_ascii=False).encode(), "application/json", verb == "HEAD")

        gpu = path == "/api/gpu" and self.cfg.switch is not None
        remake_ = self.cfg.fine and (path == "/api/remake" or path.startswith("/api/remake/"))
        if verb not in (("GET", "POST") if gpu else ("POST",) if path == "/api/remake" and remake_ else ("GET", "DELETE") if remake_ else ("GET", "HEAD")):
            return await say(405, {"code": "method"})
        if gpu and not self.cfg.token:  # it spends money: never without a key
            return await say(401, {"code": "token", "message": "접속 열쇠 없이 켠 서버에서는 GPU를 켤 수 없습니다"})
        if self.cfg.token:
            if self.guard.blocked(who) and not self.cfg.shared_address:
                self.counts["auth_blocked"] += 1
                return await say(429, {"code": "too_many", "message": "틀린 열쇠로 여러 번 접속했습니다. 1분 뒤에 다시 하세요"})
            kind, _, key = hdr.get("authorization", "").partition(" ")
            if kind.lower() != "bearer" or not hmac.compare_digest(key.strip().encode("utf-8", "replace"), self.cfg.token.encode()):
                if self.guard.blocked(who):
                    self.counts["auth_blocked"] += 1
                    return await say(429, {"code": "too_many", "message": "틀린 열쇠로 여러 번 접속했습니다. 1분 뒤에 다시 하세요"})
                if key:  # a request without any key is a mistake, not a guess
                    self.guard.fail(who)
                    self.counts["auth_failed"] += 1
                return await say(401, {"code": "token", "message": "접속 열쇠가 없거나 틀립니다"})
        if gpu:
            return await self._gpu(say, verb, hdr, r)
        if remake_:
            return await self._remake(say, verb, path, hdr, r)
        if path == "/api/server":
            return await say(200, self.about())
        p = path.split("/")  # "", api, results, id, name
        if len(p) == 5 and p[2] == "results":
            if not p[4]:
                d = self.files.describe(p[3])
                return await say(200 if d else 404, d or {"code": "gone", "message": "결과가 없습니다. 끝난 뒤 정해진 시간이 지나면 지워집니다"})
            part = None
            if query:
                k, _, v = query.partition("=")
                if k != "part" or not (v.isascii() and v.isdigit() and len(v) < 7):
                    return await say(400, {"code": "part", "message": "part: a number from 0"})
                part = int(v)
            got = self.files.get(p[3], p[4], part)
            if got is None:
                return await say(404, {"code": "gone", "message": "결과가 없습니다. 끝난 뒤 정해진 시간이 지나면 지워집니다"})
            return await self._http(w, 200, got[0], got[1], verb == "HEAD")
        await say(404, {"code": "not_found"})

    async def _remake(self, say, verb: str, path: str, hdr: dict, r) -> None:
        """L-012: ``POST /api/remake`` (body: a binary message ``{"type": "remake", "options": {...}}`` + material file) -> 202 and an id; ``GET /api/remake/<id>`` -> how far it is, then the files as
        ``result``; ``DELETE``: not wanted any more. One at a time, none while somebody films. The material is on this machine's disk only while it is worked on."""
        c, cur = self.cfg, self.remade
        if verb != "POST":
            if cur is None or path != f"/api/remake/{cur['id']}":
                return await say(404, {"code": "gone", "message": "그런 작업이 없습니다"})
            if verb == "DELETE":
                cur["stop"] = True
            res = self.files.describe(cur["result"]) if cur["result"] else None
            return await say(200, {**{k: cur[k] for k in ("id", "state", "step", "done", "why", "seconds", "mesh")}, "result": res})
        if self.closing:
            return await say(503, {"code": "closing", "message": "서버가 곧 꺼집니다"})
        if self.session is not None or (cur is not None and cur["state"] == "running"):
            return await say(409, {"code": "busy", "message": "다른 작업이 진행 중입니다. 잠시 뒤에 다시 하세요"})
        n = hdr.get("content-length", "")
        if not (n.isascii() and n.isdigit()) or int(n) < 64:
            return await say(400, {"code": "body", "message": "a binary message with a material file is needed"})
        if int(n) > c.max_material_bytes + 2 ** 16:
            return await say(413, {"code": "too_large", "message": f"재료 파일이 {c.max_material_bytes / 2 ** 20:.0f} MiB보다 큽니다", "limit": c.max_material_bytes})
        if shutil.disk_usage(c.out).free < c.min_free_bytes:
            return await say(503, {"code": "disk", "message": "서버에 빈 자리가 없습니다"})
        cur = self.remade = {"id": secrets.token_urlsafe(12), "state": "running", "step": "upload", "done": 0.0, "why": None, "seconds": None, "mesh": None, "result": None, "stop": False, "task": None}  # before the first await: nobody else gets in
        try:
            data = await asyncio.wait_for(r.readexactly(int(n)), 300.0)
            h, body = P.unpack(data)
            del data
            if h.get("type") != "remake":
                raise P.ProtocolError("type: remake")
            o = remake.options(h.get("options"))
        except remake.OptionsError as exc:
            cur.update(state="failed", why="options")
            return await say(400, {"code": "bad_options", "field": exc.field, "allowed": exc.allowed, "message": str(exc)[:200]})
        except (P.ProtocolError, asyncio.TimeoutError, asyncio.IncompleteReadError) as exc:
            cur.update(state="failed", why="body")
            return await say(400, {"code": "body", "message": P.plain(str(exc))[:200] or type(exc).__name__})
        except BaseException:
            cur.update(state="failed", why="body")
            raise

        async def go():
            d, t0 = Path(c.out) / "_remake" / cur["id"], server_ms()
            loop = asyncio.get_running_loop()

            def put():
                d.mkdir(parents=True)
                (d / material.NAME).write_bytes(body)

            def tell(step, x):
                cur.update(step=step, done=x)
                self.last_used = time.time()

            try:
                await loop.run_in_executor(None, put)
                got, why, _ = await self.run_remake(d, o, lambda: cur["stop"] or self.stopping, tell)
                if "mesh.json" in got:
                    k = self.files.put(got)["id"]
                    loop.call_later(c.result_keep_s + 1.0, self.files.purge)
                    cur.update(state="done", step=None, done=1.0, result=k, mesh={"status": "OK", **mesh_summary(got)})
                else:
                    cur.update(state="failed", why=why.get("material") or why.get("mesh") or why.get("all") or "unknown")
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc()
                cur.update(state="failed", why=type(exc).__name__)
            finally:
                cur.update(seconds=round((server_ms() - t0) / 1000.0, 1), task=None)
                self.last_used = time.time()
                await loop.run_in_executor(None, lambda: shutil.rmtree(d, ignore_errors=True))

        cur["task"] = asyncio.create_task(go())
        await say(202, {k: cur[k] for k in ("id", "state", "step", "done")})

    async def _gpu(self, say, verb: str, hdr: dict, r) -> None:
        """The key was right. Only a POST with ``{"action": "on", "confirm": true}`` starts anything."""
        if verb == "GET":
            return await say(200, await self.cfg.switch.status())
        n = hdr.get("content-length", "")
        if hdr.get("content-type", "").split(";")[0].strip().lower() != "application/json" or not (n.isascii() and n.isdigit()) or int(n) > 1024:
            return await say(400, {"code": "body", "message": "a small JSON body is needed"})
        try:
            o = json.loads(await asyncio.wait_for(r.readexactly(int(n)), 10.0))
            action, sure = o.get("action"), o.get("confirm") is True
        except (ValueError, AttributeError, RecursionError):
            return await say(400, {"code": "body", "message": "JSON"})
        if action == "off":
            return await say(*await self.cfg.switch.off())
        if action == "on" and sure:
            return await say(*await self.cfg.switch.on())
        await say(400, {"code": "action", "message": "action: on (with confirm: true) or off"})

    async def _http(self, w, code: int, body: bytes, ctype: str, head_only: bool = False) -> None:
        text = {200: "OK", 202: "Accepted", 413: "Payload Too Large", 400: "Bad Request", 401: "Unauthorized", 404: "Not Found", 405: "Method Not Allowed", 409: "Conflict", 429: "Too Many Requests", 502: "Bad Gateway", 503: "Service Unavailable"}[code]
        w.write(f"HTTP/1.1 {code} {text}\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\nConnection: close\r\n{getattr(w, 'cors', '')}{self.headers}\r\n".encode()
                + (b"" if head_only else body))
        await asyncio.wait_for(w.drain(), 120.0)  # a client that stops reading does not hold its place for ever
        w.close()

    # ------------------------------------------------------------------ WebSocket
    async def _refuse(self, ws: WebSocket, code: str, message: str, retry_s: Optional[float] = None, **more) -> None:
        try:
            await asyncio.wait_for(ws.send(P.dumps({"type": "error", "code": code, "message": message, "retry_s": retry_s, **more})), 5.0)
        except asyncio.TimeoutError:
            return ws.abort()
        await ws.close(1008 if retry_s is None else 1013, code)

    async def _hello(self, ws: WebSocket, who: str) -> Optional[dict]:
        """First message -> hello with the right key, or None (refused). Everything before this point is small and short."""
        if self._n_pending >= self.cfg.max_pending or self._pending.get(who, 0) >= self.cfg.max_pending_client:
            self.counts["refused_pending"] += 1
            await self._refuse(ws, "too_many", "접속이 너무 많습니다", 5)
            return None
        if self.guard.blocked(who) and not self.cfg.shared_address:
            self.counts["auth_blocked"] += 1
            await self._refuse(ws, "too_many", "틀린 열쇠로 여러 번 접속했습니다. 1분 뒤에 받은 주소를 그대로 다시 여세요")
            return None
        self._n_pending += 1
        self._pending[who] = self._pending.get(who, 0) + 1
        try:
            first = await asyncio.wait_for(ws.recv(), self.cfg.hello_timeout_s)
        finally:
            self._n_pending -= 1
            self._pending[who] -= 1
            if not self._pending[who]:
                del self._pending[who]
        why = None
        try:
            hello = P.parse_text(first if isinstance(first, str) else "")
        except P.ProtocolError as exc:
            hello, why = {}, exc
        key = hello.get("token")  # the key first: without it nobody learns more than "wrong key"
        if why is None and self.cfg.token and not hmac.compare_digest((key if isinstance(key, str) else "").encode("utf-8", "replace"), self.cfg.token.encode()):
            self.guard.fail(who)
            self.counts["auth_failed"] += 1
            await self._refuse(ws, "token", "접속 열쇠가 틀립니다. 받은 주소를 # 뒤까지 그대로 여세요")
            return None
        try:
            if why:
                raise why
            hello = P.check_hello(hello)
        except P.OptionError as exc:
            await self._refuse(ws, "bad_options", str(exc)[:200], field=exc.field, allowed=exc.allowed)
            return None
        except (P.ProtocolError, RecursionError) as exc:
            await self._refuse(ws, "bad_hello", str(exc)[:200])
            return None
        ws.max_size = self.cfg.max_message_bytes
        return hello

    async def _ws(self, ws: WebSocket, who: str = "") -> None:
        self._conns.add(ws)
        sess: Optional[LiveSession] = None
        t_open = server_ms()
        try:
            hello = await self._hello(ws, who)
            t_hello = server_ms()
            if hello is None:
                return
            if self.load_error:
                return await self._refuse(ws, "model", self.load_error)
            if not self.ready.is_set():
                return await self._refuse(ws, "loading", "모델을 준비하고 있습니다", 3)
            cur, chosen = self.session, None
            if not hello.get("resume"):
                try:
                    chosen = self.choose(hello)
                except P.OptionError as exc:
                    return await self._refuse(ws, "bad_options", str(exc)[:200], field=exc.field, allowed=exc.allowed)
            if hello.get("resume"):
                key = str(hello["resume"])
                if key in self.finals:  # it ended while the phone was away: here is the result
                    await ws.send(self.finals[key])
                    return await ws.close()
                if cur is None or not hmac.compare_digest(key.encode(), cur.token.encode()):
                    return await self._refuse(ws, "resume", "이어서 할 세션이 없습니다")
                sess = cur
            elif self.closing:
                return await self._refuse(ws, "closing", "서버가 곧 꺼집니다. 새로 시작할 수 없습니다")
            elif cur is not None and cur.over:  # its result is out; a worker process is being started again (QA L-009 F3)
                return await self._refuse(ws, "preparing", "서버가 다음 촬영을 준비 중입니다. 잠시 기다려 주세요", 3)
            elif cur is not None:
                return await self._refuse(ws, "busy", "다른 세션이 진행 중입니다", 5)
            else:
                sess = self.session = LiveSession(self, hello, chosen)
            await sess.attach(ws, bool(hello.get("resume")))
            sess.greeted = sess.greeted or {"open_to_hello_ms": t_hello - t_open, "hello_to_welcome_ms": server_ms() - t_hello}
            while True:
                msg = await ws.recv()
                t = sess.last_heard = server_ms()  # the whole message is in
                try:
                    if isinstance(msg, str):
                        await sess.on_text(P.parse_text(msg), t)
                    else:
                        await sess.on_binary(msg, t)
                except WsClosed:
                    raise
                except Exception as exc:  # noqa: BLE001 - one bad message never ends a session (QA L-006 L1)
                    if not isinstance(exc, P.ProtocolError):
                        traceback.print_exc()
                        exc = type(exc).__name__  # its text may repeat what the phone sent
                    exc = P.plain(str(exc))
                    sess.events.append({"t": t, "event": "protocol_error", "error": str(exc)[:200]})
                    if len(sess.events) > 1000:
                        return await self._refuse(ws, "protocol", "잘못된 메시지가 너무 많습니다")
                    await ws.send(P.dumps({"type": "error", "code": "message", "message": str(exc)[:200], "retry_s": None}))
        except (WsClosed, asyncio.TimeoutError):
            pass
        finally:
            self._conns.discard(ws)
            if sess is not None:
                sess.detach(ws)
            if not ws.closed:
                await ws.close()


def parse_args(argv=None):
    ap = argparse.ArgumentParser(prog="python3 -m live.net.server", description="PATCHWORK-LIVE L4 v0: phone camera -> pipeline -> phone")
    ap.add_argument("--out", type=Path, required=True, help="recorded sessions go to <out>/zz-misc/<session_id>")
    ap.add_argument("--method", default="SYN-PTS")
    ap.add_argument("--runner", default="inproc", choices=("inproc", "resident", "worker"))
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--truth", type=Path, help="SYN-* methods only")
    ap.add_argument("--weights")
    ap.add_argument("--host", default="127.0.0.1", help="0.0.0.0 to be reachable from outside")
    ap.add_argument("--port", type=int, default=8000, help="0 = any free port")
    ap.add_argument("--token", help="access key in the page address (#t=...); made up when --host is not localhost")
    ap.add_argument("--no-token", action="store_true", help="no access key even when reachable from outside")
    ap.add_argument("--behind-proxy", action="store_true", help="a tunnel or proxy exposes this localhost port: use an access key")
    ap.add_argument("--cert", type=Path), ap.add_argument("--key", type=Path)
    ap.add_argument("--preset", default="preview", choices=sorted(PRESETS))
    ap.add_argument("--warm-start", type=int, default=3)
    ap.add_argument("--late-policy", default="wait", choices=("wait", "drop"), help="drop: results cannot be replayed exactly")
    ap.add_argument("--resume-timeout", type=float, default=30.0)
    ap.add_argument("--reorder-wait", type=float, default=0.4)
    ap.add_argument("--scene-code", default="S9", choices=[f"S{i}" for i in range(1, 13)], help="written to meta.json")
    ap.add_argument("--session-presets", default=options.SESSION_PRESETS, help="presets a session may choose in its hello besides --preset, joined with commas; empty = none")
    ap.add_argument("--accuracy", action="store_true", help="at the end of a session: live against one batch call (live.accuracy)")
    ap.add_argument("--t2", action="store_true", help="refine finished segments in the pauses (needs a GPU; with --device cpu a stand-in)")
    ap.add_argument("--app", type=Path, default=APP, help="folder of the front end, served at /app/ (default: live/app, if it is there)")
    options.add(ap, net=True)
    a = ap.parse_args(argv)
    if a.token is None and not a.no_token and (a.host not in ("127.0.0.1", "localhost", "::1") or a.behind_proxy):
        a.token = secrets.token_urlsafe(9)
    return a


async def amain(a) -> None:
    import signal

    cfg = ServerConfig(out=a.out, method=a.method, runner=a.runner, device=a.device, truth=a.truth, weights=a.weights, host=a.host, port=a.port, token=a.token,
                       cert=a.cert, key=a.key, resume_timeout_s=a.resume_timeout, reorder_wait_s=a.reorder_wait, recorder={"scene_code": a.scene_code},
                       settings=from_preset(a.preset, warm_start=a.warm_start, late_policy=a.late_policy, **options.settings_kw(a, net=True)),
                       presets=options.session_presets(a, warm_start=a.warm_start, late_policy=a.late_policy), app_dir=a.app, accuracy=a.accuracy, t2=a.t2,
                       t2_model=STUB_MODEL if a.t2 and a.device == "cpu" else None, max_points=a.send_max_points, send_format=a.send_format)
    srv = LiveServer(cfg)
    port = await srv.start()
    frag = f"#t={a.token}" if a.token else ""
    print(f"[server] http{'s' if a.cert else ''}://{a.host}:{port}/{frag}", flush=True)
    if a.token:
        print(f"[server] phone address = <public https address>/{frag}", flush=True)
    if srv.has_app():
        print(f"[server] front end: http{'s' if a.cert else ''}://{a.host}:{port}/app/{frag}", flush=True)
    stop = asyncio.Event()
    for s in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(s, stop.set)
    waiter = asyncio.create_task(srv.ready.wait())
    waiter.add_done_callback(lambda t: t.cancelled() or print("[server] model ready", flush=True))
    await stop.wait()
    waiter.cancel()
    await srv.stop()


def main(argv=None) -> int:
    asyncio.run(amain(parse_args(argv)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
