"""A phone made of Python: sends the frames of a recorded (or synthetic) session over a real socket (tests, L-006).

    python3 -m live.net.fake_phone --url "https://<server>/#t=<key>" --session <contract session folder> [--limit 60]

The command line checks a deployed server (TLS, WebSocket through the tunnel, latency) before a real phone is used.

Its clock is wrong on purpose (``skew_ms``, ``drift_ppm``). ``realtime=True`` captures at the session's pace, so the
latencies are measurements; ``realtime=False`` sends as fast as possible with nominal capture times (robustness and
replay tests; the latencies then mean nothing). Faults: ``drop`` (never sent), ``swap`` (neighbours exchanged),
``cut_after`` (the connection dies after these frame numbers, then resume). For delay / bandwidth use ``sim.BadNetwork``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import sys
import time
from pathlib import Path
from typing import Optional, Sequence

import numpy as np

from contracts import conventions as cv
from live.net import PROTOCOL, PROTOCOL_VERSION
from live.net import protocol as P
from live.net.timing import ClockSync
from live.net.ws import WsClosed, connect


class FakePhone:
    def __init__(self, host: str, port: int, token: Optional[str] = None, skew_ms: float = 0.0, drift_ppm: float = 0.0, realtime: bool = True,
                 encode_ms: float = 0.0, draw_ms: float = 0.0, drop: Sequence[int] = (), swap: Sequence[int] = (), cut_after: Sequence[int] = (),
                 reconnect_s: float = 0.2, mode: str = "synthetic", ssl=None, pad_to: int = 0, max_unacked: int = 1000, addr: Optional[str] = None,
                 source: str = "camera", pace: str = "real", options: Optional[dict] = None, v: str = PROTOCOL_VERSION):
        """``source`` = video | images (L-010): the frames carry their time inside the film. ``pace`` = max: sent without waiting, but not further ahead of the
        calculation than the server advises (``welcome.max_ahead``)."""
        self.source, self.pace, self.options, self.v = source, pace, options, v
        self.backlog = 0
        self.addr = addr  # connect to this IP address instead of looking ``host`` up
        self.host, self.port, self.token, self.ssl = host, port, token, ssl
        self.skew, self.drift, self.realtime = skew_ms, drift_ppm * 1e-6, realtime
        self.encode_ms, self.draw_ms = encode_ms, draw_ms
        self.drop, self.swap, self.cut_after = set(drop), set(swap), set(cut_after)
        self.reconnect_s, self.mode, self.pad_to, self.max_unacked = reconnect_s, mode, pad_to, max_unacked
        self.ws = None
        self.sync = ClockSync()
        self.map = P.MapMirror()
        self.unacked: dict = {}
        self.resume: Optional[str] = None
        self.welcome: Optional[dict] = None
        self.final: Optional[dict] = None
        self.maps: list = []
        self.previews: list = []  # L-008
        self.statuses: list = []
        self.acks: list = []
        self.errors: list = []
        self.n_connects = 0
        self.refined: list = []  # L-009
        self.up = asyncio.Event()
        self.finished = asyncio.Event()
        self._t0 = time.perf_counter()

    def now(self) -> float:
        return self.skew + (time.perf_counter() - self._t0) * 1000.0 * (1.0 + self.drift)

    def hello(self) -> dict:
        h = {"type": "hello", "protocol": PROTOCOL, "v": self.v, "token": self.token}
        if self.resume:
            return {**h, "resume": self.resume}
        return {**h, "device": {"id": "fake", "model": "fake phone (python)", "platform": "android", "ua": "live.net.fake_phone"},
                "clock": {"t_ms": self.now(), "utc_ms": time.time() * 1000.0}, "pose_convention": cv.CONVENTION_ID, "capture": {"mode": self.mode, "fps": None, **({} if self.source == "camera" else {"source": self.source, "pace": self.pace})},
                **({"options": self.options} if self.options is not None else {})}

    async def _open(self) -> None:
        self.ws = await connect(self.host, self.port, ssl=self.ssl, addr=self.addr)
        self.n_connects += 1
        await self.ws.send(P.dumps(self.hello()))
        self._reader = asyncio.create_task(self._read(self.ws))

    async def _read(self, ws) -> None:
        try:
            while True:
                m = await ws.recv()
                t = self.now()
                if isinstance(m, bytes):
                    h, payload = P.unpack(m)
                    if h["type"] == "preview":
                        self.map.apply_preview(h, payload)
                        self.previews.append({"preview_id": h["preview_id"], "frames": h["frames"], "bytes": len(m)})
                        await ws.send(P.dumps({"type": "preview_shown", "preview_id": h["preview_id"], "t_recv": t, "t_shown": self.now()}))
                        continue
                    if h["type"] == "refined":
                        self.refined.append({**h, **P.decode_refined(h, payload)})
                        continue
                    self.map.apply(h, payload)
                    if self.draw_ms:
                        await asyncio.sleep(self.draw_ms / 1000.0)
                    self.maps.append({k: h[k] for k in ("update", "covers", "n", "n_removed", "reset", "more", "map_id")} | {"bytes": len(m)})
                    await ws.send(P.dumps({"type": "shown", "map_id": h["map_id"], "t_recv": t, "t_shown": self.now()}))
                    continue
                h = P.parse_text(m)
                k = h["type"]
                if k == "pong":
                    self.sync.add(h["t0"], h["t1"], h["t2"], t)
                    await ws.send(P.dumps({"type": "clock", "samples": [[h["t0"], h["t1"], h["t2"], t]]}))
                elif k == "ack":
                    self.unacked.pop(h["seq"], None)
                    self.acks.append(h)
                    self.backlog = h.get("backlog", 0)
                elif k == "welcome":
                    self.resume, self.welcome = h["resume"], h
                    self.up.set()
                elif k == "status":
                    self.statuses.append(h)
                    self.backlog = h.get("backlog", 0)
                elif k == "final":
                    self.final = h
                    self.finished.set()
                    self.up.set()  # after a reconnect the result can come instead of a welcome
                    return
                elif k == "error":
                    self.errors.append(h)
        except WsClosed:
            self.up.clear()
            if self.resume is None:
                self.finished.set()  # refused

    async def _ping(self, n: int, gap: float) -> None:
        for _ in range(n):
            await self.ws.send(P.dumps({"type": "ping", "t0": self.now()}))
            await asyncio.sleep(gap)

    async def _pinger(self) -> None:
        while not self.finished.is_set():
            await asyncio.sleep(1.0)
            try:
                if self.up.is_set():
                    await self._ping(1, 0)
            except WsClosed:
                pass

    async def _cut_and_resume(self) -> None:
        self.ws.abort()
        self.up.clear()
        await self._reader
        await asyncio.sleep(self.reconnect_s)
        await self._open()
        await asyncio.wait_for(self.up.wait(), 10)
        for k in sorted(self.unacked):
            await self.ws.send(self.unacked[k])

    async def _wait_final(self, timeout: float) -> None:
        """The result, also when the connection breaks while the server computes the last part."""
        end = time.perf_counter() + timeout
        while not self.finished.is_set():
            if time.perf_counter() > end:
                raise asyncio.TimeoutError("no result from the server")
            fin = asyncio.create_task(self.finished.wait())
            await asyncio.wait({fin, self._reader}, timeout=1.0, return_when=asyncio.FIRST_COMPLETED)
            fin.cancel()
            if self._reader.done() and not self.finished.is_set():
                await asyncio.sleep(self.reconnect_s)
                try:
                    await self._open()
                except (OSError, WsClosed):
                    self._reader = asyncio.create_task(asyncio.sleep(1.0))
                    continue
                await asyncio.wait_for(self.up.wait(), 10)
                if not self.finished.is_set():
                    for k in sorted(self.unacked):
                        await self.ws.send(self.unacked[k])
                    await self.ws.send(P.dumps({"type": "stop", "last_seq": self.last_seq}))

    async def run(self, frames: list, timeout: float = 120.0) -> dict:
        """``frames``: dicts {t (s), jpeg, w, h, pose?, projection?, gps?}; the index is the sequence number."""
        tap = self.now()
        await self._open()
        up, fin = asyncio.create_task(self.up.wait()), asyncio.create_task(self.finished.wait())
        await asyncio.wait({up, fin}, timeout=15, return_when=asyncio.FIRST_COMPLETED)
        up.cancel(), fin.cancel()
        if not self.up.is_set():
            return {"refused": self.errors[-1] if self.errors else {"code": "no welcome"}}
        await self.ws.send(P.dumps({"type": "start", "t_tap": tap, "t_camera": tap, "t_welcome": self.now()}))
        await self._ping(8, 0.02)
        await asyncio.sleep(0.05)
        pinger = asyncio.create_task(self._pinger())
        start = self.now()
        order = list(range(len(frames)))
        for k in self.swap:
            if k + 1 < len(order):
                order[k], order[k + 1] = order[k + 1], order[k]
        try:
            for i in order:
                fr = frames[i]
                nominal = start + (fr["t"] - frames[0]["t"]) * 1000.0
                film, ahead = self.source != "camera", (self.welcome or {}).get("max_ahead") or 30
                while film and self.pace == "max" and (self.backlog + len(self.unacked) > ahead) and self.up.is_set() and not self.finished.is_set():
                    await asyncio.sleep(0.01)
                if self.realtime and not (film and self.pace == "max"):
                    wait = nominal - self.now()
                    if wait > 0:
                        await asyncio.sleep(wait / 1000.0)
                tc = self.now() if self.realtime and i not in self.swap and i - 1 not in self.swap else nominal
                if i in self.drop:
                    continue
                if self.encode_ms:
                    await asyncio.sleep(self.encode_ms / 1000.0)
                h = {"type": "frame", "seq": i, "t_capture": tc, "t_send": self.now() if self.realtime else tc, "w": fr["w"], "h": fr["h"], "t_capture_src": "synthetic"}
                if film:
                    h.update(t_media=(fr["t"] - frames[0]["t"]) * 1000.0, t_capture_src="media")
                h.update({k: fr[k] for k in ("pose", "projection", "gps") if k in fr})
                msg = P.pack(h, fr["jpeg"] + b"\0" * max(0, self.pad_to - len(fr["jpeg"])))
                self.unacked[i] = msg
                try:
                    await self.ws.send(msg)
                except WsClosed:
                    await self._cut_and_resume()
                if i in self.cut_after:
                    await self._cut_and_resume()
                if not self.realtime:
                    await asyncio.sleep(0)
            self.last_seq = len(frames) - 1
            try:
                await self.ws.send(P.dumps({"type": "stop", "last_seq": self.last_seq}))
            except WsClosed:
                pass  # _wait_final connects again
            await self._wait_final(timeout)
        finally:
            pinger.cancel()
            await self.ws.close()
        return {"final": self.final, "maps": self.maps, "previews": self.previews, "sync": self.sync.summary(), "n_connects": self.n_connects}


async def http_get(host: str, port: int, path: str, token: Optional[str] = None, verb: str = "GET", ssl=None, body: Optional[bytes] = None) -> tuple:
    """-> (status, headers, body) of the server's HTTP side (``/api/...``, L-010). ``body``: sent along (POST)."""
    r, w = await asyncio.open_connection(host, port, ssl=ssl)
    try:
        w.write(f"{verb} {path} HTTP/1.1\r\nHost: {host}\r\n{f'Authorization: Bearer {token}' + chr(13) + chr(10) if token else ''}"
                 f"{'' if body is None else f'Content-Type: application/octet-stream{chr(13)}{chr(10)}Content-Length: {len(body)}{chr(13)}{chr(10)}'}Connection: close\r\n\r\n".encode() + (body or b""))
        await w.drain()
        data = await r.read()
    finally:
        w.close()
    head, _, body = data.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    return int(lines[0].split(" ")[1]), {k.strip().lower(): v.strip() for k, _, v in (x.partition(":") for x in lines[1:])}, body


async def fetch_result(host: str, port: int, token: Optional[str], result: dict, ssl=None) -> dict:
    """Every file of ``final.result``, part by part -> {name: bytes}; the checksums must fit."""
    import hashlib

    out = {}
    for f in result["files"]:
        parts = [await http_get(host, port, f"{result['path']}{f['name']}?part={k}", token, ssl=ssl) for k in range(f["parts"])]
        if any(c != 200 for c, _, _ in parts):
            raise OSError(f"{f['name']}: answers {[c for c, _, _ in parts]}")
        out[f["name"]] = b"".join(b for _, _, b in parts)
        if len(out[f["name"]]) != f["bytes"] or hashlib.sha256(out[f["name"]]).hexdigest() != f["sha256"]:
            raise OSError(f"{f['name']}: damaged")
    return out


async def remake(host: str, port: int, token: Optional[str], material: bytes, options: Optional[dict] = None, ssl=None, wait_s: float = 600.0) -> tuple:
    """L-012: ``POST /api/remake`` and wait -> (last state, {name: bytes} or the refusal)."""
    c, _, b = await http_get(host, port, "/api/remake", token, "POST", ssl, P.pack({"type": "remake", "options": options or {}}, material))
    j = json.loads(b)
    if c != 202:
        return {"state": "refused", "status": c, **j}, {}
    end = asyncio.get_running_loop().time() + wait_s
    while asyncio.get_running_loop().time() < end:
        j = json.loads((await http_get(host, port, f"/api/remake/{j['id']}", token, ssl=ssl))[2])
        if j["state"] != "running":
            break
        await asyncio.sleep(0.5)
    return j, await fetch_result(host, port, token, j["result"], ssl) if j.get("result") else {}


def session_frames(session_dir, limit: Optional[int] = None) -> list:
    """Frames of a contract session folder for :meth:`FakePhone.run` (no poses: a getUserMedia phone has none)."""
    from recon.eval.session import load_session

    s = load_session(Path(session_dir), validate=False)
    w, h = s.image_size()
    ids = s.frame_ids[:limit] if limit else s.frame_ids
    return [{"t": float(t), "jpeg": Path(s.rgb[f]).read_bytes(), "w": w, "h": h} for f, t in zip(ids, s.t)]


def with_poses(frames: list, c2w: np.ndarray, K: dict) -> list:
    """Add poses and WebXR projection matrices, as the ``webxr`` capture mode sends them."""
    out = []
    for fr, T in zip(frames, c2w):
        p, q = cv.matrix_to_pose(T)
        out.append({**fr, "pose": {"p": [float(v) for v in p], "q": [float(v) for v in q]},
                    "projection": [float(v) for v in cv.intrinsics_to_webxr_projection(K["fx"], K["fy"], K["cx"], K["cy"], fr["w"], fr["h"])]})
    return out


def pick(n: int, frac: float, seed: int, first: int = 1) -> list:
    rng = random.Random(seed)
    return [i for i in range(first, n) if rng.random() < frac]


def client_tls():
    """Default certificate checks; some Python builds do not find the system's certificates by themselves."""
    import ssl

    ctx = ssl.create_default_context()
    f = Path("/etc/ssl/certs/ca-certificates.crt")
    if not ctx.cert_store_stats().get("x509_ca") and f.is_file():
        ctx.load_verify_locations(str(f))
    return ctx


def split_url(url: str) -> tuple:
    """Page address -> (host, port, tls, key)."""
    from urllib.parse import parse_qs, urlsplit

    u = urlsplit(url)
    q, tls = parse_qs(u.fragment), u.scheme == "https"
    return u.hostname, u.port or (443 if tls else 80), tls, (q.get("t") or q.get("k") or [None])[0]


def main(argv=None) -> int:

    ap = argparse.ArgumentParser(prog="python3 -m live.net.fake_phone")
    ap.add_argument("--url", required=True, help="the page address, with #t=<key> if the server uses one")
    ap.add_argument("--session", required=True, type=Path)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--source", default="camera", choices=P.SOURCES)
    ap.add_argument("--pace", default="real", choices=P.PACES, help="with --source video: as fast as filmed, or as fast as it goes")
    ap.add_argument("--preset"), ap.add_argument("--no-refine", action="store_true"), ap.add_argument("--no-compare", action="store_true")
    ap.add_argument("--mesh", choices=P.MESHES, help="with --result: also a mesh"), ap.add_argument("--mesh-mm", type=float)
    ap.add_argument("--final", action="store_true", help="the calculation after the session"), ap.add_argument("--material", action="store_true"), ap.add_argument("--mesh-options", type=json.loads, help="JSON, see PROTOCOL.md")
    ap.add_argument("--result", type=Path, help="ask for the result files and write them to this folder")
    a = ap.parse_args(argv)
    host, port, tls, key = split_url(a.url)
    opt = {**({"preset": a.preset} if a.preset else {}), **({"refine": False} if a.no_refine else {}), **({"compare": False} if a.no_compare else {}), **({"result": True} if a.result else {}),
           **({"mesh": a.mesh} if a.mesh else {}), **({"mesh_mm": a.mesh_mm} if a.mesh_mm else {}),
           **({"final": True} if a.final else {}), **({"material": True} if a.material else {}), **({"mesh_options": a.mesh_options} if a.mesh_options is not None else {})}
    ph = FakePhone(host, port, token=key, ssl=client_tls() if tls else None, source=a.source, pace="max" if a.source == "images" else a.pace, options=opt or None)

    async def go():
        r = await ph.run(session_frames(a.session, a.limit), timeout=600)
        if a.result and ((r.get("final") or {}).get("result") or {}).get("id"):
            a.result.mkdir(parents=True, exist_ok=True)
            for n, b in (await fetch_result(host, port, key, r["final"]["result"], client_tls() if tls else None)).items():
                (a.result / n).write_bytes(b)
        return r

    r = asyncio.run(go())
    if "refused" in r:
        print(f"[fake phone] refused: {r['refused']}")
        return 1
    print(json.dumps({"final": r["final"], "clock": r["sync"], "map_points": len(ph.map.pts)}, indent=1, ensure_ascii=False))
    return 0 if not r["final"]["error"] else 1


if __name__ == "__main__":
    sys.exit(main())
