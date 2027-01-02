"""Everything around the live server on a rented machine (L-007): public address, self check, results of every session, end.

    python3 -m live.net.serve --mode cpu --run <folder> --tag serve-x --public local --minutes 0       # try it here
    (on the machine: tools/open_data/hf_job_entry.sh with STAGE=serve)

Order: model -> server with a random key -> cloudflared quick tunnel -> self check through the public address -> ``PHONE_URL=``
-> phones -> end (``--minutes`` or SIGTERM). Lines for whoever reads the job log start with a fixed word:

    TUNNEL_URL=https://....trycloudflare.com             the address without the key, before anything is checked
    APP_URL=https://....trycloudflare.com/app/#t=<key>   the front end, next to PHONE_URL=, if live/app is there
    PHONE_URL=https://....trycloudflare.com/#t=<key>     only after SELFCHECK=ok; again whenever it changes, and once a minute while nobody films
    SELFCHECK=ok ... | SELFCHECK=fail(<stage>: <reason>)
    SESSION <n>: frames=... e2e_newest_median=... uplink=... server=... downlink=...
    SESSION <n> server parts: | first point: | t2: | accuracy:     (L-008 / L-009; accuracy = live against one batch call, not against a truth)
    TUNNEL= | MODEL= | UPLOAD= | SERVER_END=             what happened, with the reason when something failed

Photos: received frames exist only in ``<run>/live`` on this machine's own disk and are deleted as soon as their session's
numbers are written (with ``--accuracy`` after the batch call, which has a time limit), before the upload. What was made from them on the way (outputs of
the calls, refined segments) goes at the end of the session too, however it ended: ``SESSION <n> disk: photos_left=0 derived_left=0``. ``<run>/public`` is all that is ever uploaded: numbers, point maps, no photos. The uploader
(``tools/open_data/serve_upload.py``, a separate process) checks that again and refuses otherwise.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import secrets
import shutil
import signal
import socket
import statistics
import sys
import tempfile
import time
import traceback
import urllib.request
from collections import deque
from pathlib import Path
from typing import Optional

import numpy as np

from live import accuracy, options
from live.controls import from_preset
from live.net.fake_phone import FakePhone, client_tls, session_frames, split_url
from live.net.server import APP, LiveServer, LiveSession, ServerConfig
from live.net.ws import USER_AGENT, WsClosed
from live.refiner import STUB_MODEL
from live.run import _clean
from live.window import accel_report, accel_text

REPO = Path(__file__).resolve().parents[2]
URL_RE = re.compile(r"https://(?!api\.)[a-z0-9]+(?:-[a-z0-9]+)*\.trycloudflare\.com")  # api. = the service in cloudflared's error lines
CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f-\x9f]")
PICTURES = {".jpg", ".jpeg", ".png", ".webp", ".heic"}
EXIT = {"ok": 0, "model": 5, "tunnel": 3, "selfcheck": 4, "time": 6}
ORIGIN_RE = re.compile(r"https://[a-z0-9]([a-z0-9.-]*[a-z0-9])?(:\d{1,5})?|http://(127\.0\.0\.1|localhost):\d{1,5}")
MIN_LEFT_S = 60.0  # no new session when less than this is left


def allowed_origins(text: str) -> tuple:
    """``LIVE_ORIGINS`` (F-005): the addresses whose pages may read this server's answers, e.g. the front end at a fixed address. Exact ones,
    joined with commas; no ``*``. Empty = none, as before. The access key is needed all the same."""
    out = tuple(dict.fromkeys(re.sub(r"^(https://[^/:]+):443$", r"\1", x.strip().rstrip("/")) for x in text.split(",") if x.strip()))  # a browser never writes :443
    for x in out:
        if not ORIGIN_RE.fullmatch(x):
            raise ValueError(f"LIVE_ORIGINS: {x[:100]!r} is not an address like https://name.example (no path, no *)")
    return out


class Log:
    """Lines to stdout (the job log) and, without the key, to a file that is uploaded."""

    def __init__(self, path: Path, secret: str):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path, self.secret = path, secret

    def __call__(self, text: str) -> None:
        print(text, flush=True)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(time.strftime("%H:%M:%SZ ", time.gmtime()) + CONTROL.sub("", text.replace(self.secret, "<key>")) + "\n")


# ====================================================================== public address
class TunnelError(RuntimeError):
    pass


class LocalAddress:
    """Test path: this machine's own address as the "public" one (no TLS)."""

    def __init__(self, port: int):
        self.url, self.port = None, port

    async def start(self) -> str:
        self.url = f"http://127.0.0.1:{self.port}"
        return self.url

    async def stop(self) -> None:
        pass

    def dead(self) -> bool:
        return False


class Tunnel:
    """A cloudflared quick tunnel. ``start`` returns the address once cloudflared is connected, or raises with its last lines."""

    def __init__(self, binary: str, port: int, log, log_path: Path, wait_s: float = 45.0, pauses=(5, 15, 30, 60), protocols=("auto", "http2")):
        self.binary, self.port, self.log, self.log_path = binary, port, log, Path(log_path)
        self.wait_s, self.pauses, self.protocols = wait_s, pauses, protocols
        self.proc = self.url = self._reader = None
        self.tail: deque = deque(maxlen=60)
        self.home = tempfile.mkdtemp(prefix="cloudflared_")  # a config.yaml in ~/.cloudflared would switch quick tunnels off

    def dead(self) -> bool:
        return self.proc is None or self.proc.returncode is not None

    async def start(self) -> str:
        n = len(self.pauses) + 1
        for k in range(n):
            proto = self.protocols[k % len(self.protocols)]  # auto = QUIC first; http2 where outgoing UDP is blocked
            self.log(f"TUNNEL=starting (try {k + 1}/{n}, protocol {proto})")
            try:
                return await self._once(proto)
            except (TunnelError, OSError) as exc:
                self.log(f"TUNNEL=failed(try {k + 1}/{n}: {exc})")
                for ln in list(self.tail)[-12:]:
                    self.log(f"  cloudflared| {ln}")
                await self.stop()
                if isinstance(exc, OSError):
                    raise TunnelError(f"cannot run {self.binary}: {exc}") from None
            if k < len(self.pauses):
                await asyncio.sleep(self.pauses[k])
        raise TunnelError(f"no tunnel after {n} tries (see the cloudflared lines above)")

    async def _once(self, proto: str) -> str:
        self.url, connected = None, asyncio.Event()
        self.tail.clear()
        env = {"HOME": self.home, "PATH": os.environ.get("PATH", "/usr/bin:/bin")}  # nothing else: no HF_TOKEN for a downloaded program
        self.proc = await asyncio.create_subprocess_exec(
            self.binary, "tunnel", "--no-autoupdate", "--protocol", proto, "--url", f"http://127.0.0.1:{self.port}",
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=env, limit=2 ** 20)

        async def read(proc):
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as f:
                while True:
                    try:
                        ln = await proc.stdout.readline()
                    except ValueError:  # an overlong line
                        continue
                    if not ln:
                        return
                    ln = ln.decode("utf-8", "replace").rstrip()
                    f.write(ln + "\n")
                    f.flush()
                    self.tail.append(ln[:300])
                    m = URL_RE.search(ln)
                    if m and self.url is None:
                        self.url = m.group(0)
                    if "Registered tunnel connection" in ln:
                        connected.set()

        self._reader = asyncio.create_task(read(self.proc))
        end = time.monotonic() + self.wait_s
        while time.monotonic() < end:
            if self.url and connected.is_set():
                self.log(f"TUNNEL=connected (protocol {proto}, {self.wait_s - (end - time.monotonic()):.0f} s)")
                return self.url
            if self.proc.returncode is not None:
                await asyncio.wait({self._reader}, timeout=2)
                raise TunnelError(f"cloudflared ended with code {self.proc.returncode}")
            await asyncio.sleep(0.1)
        raise TunnelError(f"after {self.wait_s:.0f} s: address {'yes' if self.url else 'no'}, connection {'yes' if connected.is_set() else 'no'}")

    async def stop(self) -> None:
        p, self.proc = self.proc, None
        if p is not None and p.returncode is None:
            p.terminate()
            try:
                await asyncio.wait_for(p.wait(), 10)
            except asyncio.TimeoutError:
                p.kill()
                await p.wait()
        if self._reader:
            await asyncio.wait({self._reader}, timeout=2)


def lookup(host: str) -> tuple:
    """-> (address to connect to or None = normal look-up, note). A name asked for too early stays "unknown" in the local DNS
    cache for minutes, so the second try asks Cloudflare's public DNS over HTTPS."""
    try:
        socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        return None, "dns ok"
    except OSError as exc:
        first = str(exc)
    req = urllib.request.Request(f"https://1.1.1.1/dns-query?name={host}&type=A", headers={"Accept": "application/dns-json", "User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=10, context=client_tls()) as r:
        ips = [a["data"] for a in json.load(r).get("Answer", []) if a.get("type") == 1]
    if not ips:
        raise OSError(f"{host}: local DNS: {first}; 1.1.1.1: no address yet")
    return ips[0], f"local DNS: {first}; address from 1.1.1.1"


async def fetch_health(url: str, addr: Optional[str] = None, timeout: float = 10.0) -> dict:
    """GET <url>/healthz (also with a given IP address) -> its JSON."""
    host, port, tls, _ = split_url(url)

    async def go():
        ctx = client_tls() if tls else None
        r, w = await asyncio.open_connection(addr or host, port, ssl=ctx, **({"server_hostname": host} if tls and addr else {}))
        try:
            w.write(f"GET /healthz HTTP/1.1\r\nHost: {host}\r\nUser-Agent: {USER_AGENT}\r\nAccept: application/json\r\nConnection: close\r\n\r\n".encode())
            await w.drain()
            data = await r.read(65536)
            while len(data) < 65536 and (more := await r.read(65536)):
                data += more
        finally:
            w.close()
        line = data.split(b"\r\n", 1)[0].decode("latin-1")
        if " 200" not in line:
            raise OSError(f"answer {line!r}")
        a, b = data.find(b"{"), data.rfind(b"}")
        return json.loads(data[a: b + 1])

    return await asyncio.wait_for(go(), timeout)


# ====================================================================== numbers of a session
def newest_numbers(lat: dict) -> dict:
    """Medians over the newest frame of every update (the number to compare with the L-002..L-004 latency)."""
    newest = {}
    for r in (lat.get("frames") or []) if lat.get("live", True) else []:  # a film sent as fast as possible has no live latency (L-010)
        if r["total_ms"] is not None:
            newest[r["update"]] = r
    med = lambda v: statistics.median(v) if v else None  # noqa: E731
    leg = lambda *k: med([sum(r["legs_ms"][x] for x in k) for r in newest.values() if all(r["legs_ms"][x] is not None for x in k)])  # noqa: E731
    srv = (lat.get("server_breakdown") or {}).get("newest_frame") or {}
    seen = (lat.get("first_seen_ms") or {}).get("newest_frame") or {}
    return {"server_parts_ms": {k: 1000.0 * v["median"] for k, v in srv.items() if v}, "first_seen_ms": seen.get("median"), "n_updates_shown": len(newest), "e2e_newest_median_ms": med([r["total_ms"] for r in newest.values()]), "capture_to_send_ms": leg("capture_to_send"),
            "uplink_ms": leg("uplink"), "server_ms": leg("server_wait", "server_process", "server_send_wait"), "downlink_ms": leg("downlink"), "display_ms": leg("display")}


def session_line(name: str, res: dict) -> str:
    n, lat, dev = newest_numbers(res.get("latency") or {}), res.get("latency") or {}, res.get("device") or {}
    ms = lambda v: "-" if v is None else f"{v:.0f}ms"  # noqa: E731
    clk, ln = lat.get("clock") or {}, res.get("lane") or {}
    return (f"{name}: frames={res['source']['released']} e2e_newest_median={ms(n['e2e_newest_median_ms'])} uplink={ms(n['uplink_ms'])} server={ms(n['server_ms'])} "
            f"downlink={ms(n['downlink_ms'])} e2e_all_median={ms((lat.get('total_ms') or {}).get('median'))} rtt={ms(clk.get('rtt_median_ms'))} "
            f"updates={len(res['windows'])} failed_windows={sum(w.get('status') != 'OK' for w in res['windows'])} lost={res['source']['lost']} "
            f"load={'-' if ln.get('load') is None else format(ln['load'], '.2f')} skipped_windows={ln.get('skipped_windows', 0)} dropped_keyframes={ln.get('dropped_keyframes', 0)} "
            f"dropped_late_frames={ln.get('dropped_late_frames', 0)} late_policy={ln.get('late_policy')} skipped_by_phone={res['phone_dropped']} connections={res['n_connections']} mode={(res.get('capture') or {}).get('mode')} "
            f"phone={re.sub(r'[^A-Za-z0-9 _.()-]', '', str(dev.get('model')))[:30].strip().replace(' ', '_')} ended_by={res['stopped_by']} error={str(res.get('error'))[:200]}")


def keyframes_line(name: str, res: dict) -> Optional[str]:
    """L-010: why the screen was updated as often as it was, what the session chose, and how a film was sent."""
    k, i, o = res.get("keyframes"), res.get("input"), res.get("options") or {}
    if not k:
        return None
    f = lambda v, d=2: "-" if v is None else f"{v:.{d}f}"  # noqa: E731
    return (f"{name} keyframes: chosen={k['chosen']}/{k['seen']} " + " ".join(f"{a}={b}" for a, b in sorted(k["reasons"].items())) + f" interval_median={f(k['interval_median_s'])}s updates={k['updates']} "
            f"preset={o.get('preset')} refine={o.get('refine')} compare={o.get('compare')} result={o.get('result')}"
            + (f" source={i['source']} pace={i['pace']} media={f(i['media_s'], 1)}s wall={f(i['wall_s'], 1)}s speed={f(i['speed_x'])}x" if i else ""))


def mesh_line(name: str, res: dict) -> Optional[str]:
    """L-011."""
    m = res.get("mesh")
    if not m:
        return None
    p = m.get("print") or {}
    return (f"{name} mesh: {m['mode']} {m['status']}" + (f"({m['why']})" if m.get("why") else "") + (f" surface_triangles={m['surface']['triangles']}" if m.get("surface") else "")
            + (f" print={p['status']}({p['why']})" if p.get("why") else f" print={p['status']} print_triangles={p['triangles']}" if p else "")
            + (f" bytes={m['bytes'] / 1e6:.1f}MB" if m.get("bytes") else "") + f" took={m['seconds']:.1f}s (kept in memory for the client, never uploaded)")


def final_line(name: str, res: dict) -> Optional[str]:
    """L-012."""
    f, m = res.get("final"), res.get("material")
    if not f and not m:
        return None
    out = f"{name} final:"
    if f:
        h, c, t = f.get("harmony") or {}, f.get("calls") or {}, f.get("seconds") or {}
        g = lambda v: "-" if v is None else f"{v:.3f}"  # noqa: E731
        out += f" {f['status']}" + (f"({f['why']})" if f["status"] != "OK" else f" used={f['used']} frames={f['n_frames']}/{c.get('n_keyframes')} calls={c.get('calls')} harmony live={g(h.get('live'))} final={g(h.get('settled'))} steady={f.get('steady')}"
                                    f" metres_per_unit={g(f.get('metres_per_unit'))}(estimated) took={f['total_s']:.1f}s({', '.join(f'{k} {v}' for k, v in t.items())})")
    if m:
        out += f" material={m['status']}" + (f"({m['why']})" if m.get("why") else f" {m['bytes'] / 1e6:.1f}MB {m['n_frames']} frames (kept in memory for the client, never uploaded)")
    return out


def parts_line(name: str, res: dict) -> str:
    """L-008: the server share of ``session_line`` in its parts (medians over the newest frame of every update)."""
    n = newest_numbers(res.get("latency") or {})
    msg = ((res.get("latency") or {}).get("bytes") or {}).get("map_message") or {}
    ln, pv = res.get("lane") or {}, res.get("previews") or []
    f = lambda v: "-" if v is None else f"{v:.2f}"  # noqa: E731
    shown = ((res.get("latency") or {}).get("previews") or {}).get("n_shown", 0)
    return (f"{name} server parts: " + " ".join(f"{k}={v:.0f}ms" for k, v in n["server_parts_ms"].items() if k != "server") +
            f" map_message={msg.get('median', 0) / 1000:.0f}KB" + (f" first_seen_newest={n['first_seen_ms']:.0f}ms" if n["first_seen_ms"] is not None else "") +
            (f" previews={shown}/{len(pv)} preview_points={sum(p.get('n_points') or 0 for p in pv)}" if pv else "") + f" lane_load={f(ln.get('lane_load'))} accel={accel_text(res['accel']) if res.get('accel') else '-'}")


def first_line(name: str, res: dict) -> Optional[str]:
    """L-009: tap on Start -> first points, part by part, and the later messages by the way they came."""
    fp = (res.get("latency") or {}).get("first_points")
    if not fp:
        return None
    s = fp["session"]
    g = res.get("connection")
    st = " ".join(f"later_by_{k}={v['total_ms']['median']:.0f}ms({v['n']}x)" for k, v in fp["steady"].items())
    return f"{name} first point: total={s['total_ms']:.0f}ms from={s['from'].replace(' ', '_')} by={s['via']}({s['n_keyframes']} keyframes) " + " ".join(f"{k}={v:.0f}" for k, v in s["parts_ms"].items()) + f" {st}" + (f" server_side_of_connect={g['hello_to_welcome_ms']:.0f}ms" if g else "")


def t2_line(name: str, res: dict, off: Optional[str] = None) -> Optional[str]:
    t = res.get("t2_segments")
    if not t:
        return f"{name} t2: off({off})" if off else None
    s, d = t["summary"], t["t1_delay_ms"]
    f = lambda v, u="s", k=1: "-" if v is None else f"{v:.{k}f}{u}"  # noqa: E731
    w, p = d["windows"], d["previews"]
    return (f"{name} t2: segments_ready={s['ready']}/{s['closed']} in_stream={s['ready_in_stream']} left_out={s['left_out']} failed={s['failed']} keyframes={s['keyframes_refined']} "
            f"steps={','.join(map(str, s['steps'])) or '-'} latency_median={f(s['latency_median_s'])} after_stream={f(s['after_stream_s'])} "
            f"t1_delay_mean={f(w['mean_ms'], 'ms', 0)} t1_delay_max={f(w['max_ms'], 'ms', 0)} delayed={w['n_delayed']}/{w['n']} preview_delay_max={f(p['max_ms'], 'ms', 0)}"
            + (f" switched_off({s['switched_off']})" if s.get("switched_off") else "") + (f" error={next((str(x['error'])[:120] for x in t['segments'] if x['error']), '')}" if s["failed"] or s["left_out"] else ""))


def short_text(o, n: int = 400):
    """The same JSON value with every text cut: no field of the numbers is long enough to carry a picture."""
    if isinstance(o, str):
        return CONTROL.sub(" ", o)[:n]
    if isinstance(o, dict):
        return {str(k)[:80]: short_text(v, n) for k, v in o.items()}
    return [short_text(x, n) for x in o] if isinstance(o, (list, tuple)) else o


def write_public(dst: Path, sess: LiveSession, res: dict) -> None:
    """One session's numbers and point map -> the upload folder. No photo, no path of one, no GPS."""
    dst.mkdir(parents=True, exist_ok=True)
    out = short_text({k: v for k, v in res.items() if k not in ("session_dir", "accuracy")})
    if res.get("accuracy"):
        (dst / "accuracy.json").write_text(json.dumps(short_text(res["accuracy"]), indent=1, ensure_ascii=False), encoding="utf-8")
    out["newest_frame"] = newest_numbers(res.get("latency") or {})
    (dst / "latency.json").write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    net = Path(res["session_dir"]) / "net"
    for a, b in (("run.json", "run.json"), ("clock.json", "clock.json"), ("map_final.npz", "map_points.npz")):
        if (net / a).is_file():
            shutil.copyfile(net / a, dst / b)
    st = sess.state
    if st is not None and st.snapshots:
        from live import SCHEMA
        from live.timeline_page import build_page

        gm, mp = st.gmap, st.settings.map
        page = _clean({"schema": SCHEMA, "session": {"session_id": res["session_id"], "n_frames_emitted": res["source"]["released"], "n_frames_session": res["source"]["received"]},
                       "method": {"code": res["method"]["code"], "runner": res["method"]["runner"]}, "settings": st.settings.as_dict(),
                       "server_breakdown": (res.get("latency") or {}).get("server_breakdown"), "keyframes": st.keyframe_summary, "windows": st.windows, "telemetry": st.telemetry.summary(st.stream_end),
                       "map": {"n_points": len(gm), "n_exported": len(gm.export(mp.conf_min, mp.min_views)["points"])}})
        build_page(page, st, dst / "timeline.html", views=())  # points and times only


# ====================================================================== synthetic scene (self check; stand-in method)
def synthetic(root: Path, n_truth: int) -> dict:
    """15 s synthetic scene, 4 fps; the truth poses run back and forth so that a long phone session stays inside them."""
    from recon.eval import synth_scene

    b = synth_scene.build(root, duration_s=15.0, fps=4.0)
    z = dict(np.load(b["truth"]))
    n = len(z["c2w"])
    k = np.arange(max(n, n_truth)) % (2 * n - 2)
    z["c2w"] = z["c2w"][np.where(k < n, k, 2 * n - 2 - k)]
    z["t"] = np.arange(len(k)) / 4.0
    np.savez(root / "truth_long.npz", **z)
    return {"frames": session_frames(b["session"]), "truth": root / "truth_long.npz"}


# ====================================================================== the run
class Serve:
    def __init__(self, a):
        self.a, self.t0 = a, time.time()
        self.run_dir, self.public = Path(a.run), Path(a.run) / "public"
        self.key = self._new_key()
        self.log = self._new_log()
        self.stop = asyncio.Event()
        self.srv: Optional[LiveServer] = None
        self.tunnel = None
        self.url = self.addr = None
        self.checked = False
        self.told = False  # the current address is known to work: PHONE_URL= may be printed
        self.n = 0
        self.lines: list = []
        self.checks: list = []
        self.upload_lock = asyncio.Lock()
        self.end = None
        self.why_end = None

    # what live.net.space does differently (S-001)
    def _new_key(self) -> str:
        return secrets.token_urlsafe(12)

    def _new_log(self):
        return Log(self.public / "serve.log", self.key)

    def _net(self) -> dict:
        """More fields of the server's configuration."""
        return {"origins": allowed_origins(os.environ.get("LIVE_ORIGINS", ""))}

    @property
    def phone_url(self) -> str:
        return f"{self.url}/#t={self.key}"

    def _tell(self) -> None:
        self.log(f"PHONE_URL={self.phone_url}")
        if self.srv.has_app():
            self.log(f"APP_URL={self.url}/app/#t={self.key}")

    def left(self) -> float:
        return float("inf") if self.end is None else self.end - time.time()

    async def main(self) -> int:
        loop = asyncio.get_running_loop()
        for s in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(s, self._signal, s)
        state = "ok"
        try:
            work = asyncio.create_task(self._serve())
            stopped = asyncio.create_task(self.stop.wait())
            limit = max(1.0, self.a.hard_end - time.time() + 5) if self.a.hard_end else None
            await asyncio.wait({work, stopped}, return_when=asyncio.FIRST_COMPLETED, timeout=limit)
            stopped.cancel()
            if not work.done():
                if not self.stop.is_set():  # model, tunnel or self check took all the time of the job
                    state, self.why_end = "time", "the job's time is over"
                    if not self.checked:
                        self.log("SELFCHECK=fail(time: not finished before the end of the job, see the lines above)")
                work.cancel()
                await asyncio.gather(work, return_exceptions=True)
            else:
                state = work.result()
        except Exception as exc:  # noqa: BLE001 - say why, then still upload and clean up
            traceback.print_exc()
            self.log(f"SERVE=crashed({type(exc).__name__}: {exc})")
            state = "crash"
        try:
            await self._shutdown(state)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self.log(f"SERVE=shutdown problem({type(exc).__name__}: {exc})")
        shutil.rmtree(self.run_dir / "live", ignore_errors=True)  # photos and work files
        self.log(f"SERVE=ended({state}{', ' + self.why_end if self.why_end else ''}) sessions={self.n} photos_left_on_disk={self._photos()} derived_left_on_disk={self._left(self.run_dir / 'live')[1]}")
        return EXIT.get(state, 1)

    def _signal(self, s) -> None:
        self.why_end = self.why_end or f"signal {signal.Signals(s).name}"
        self.stop.set()

    def _photos(self) -> int:
        """Pictures anywhere in the run folder, counted on the disk (QA L-007 L2)."""
        return self._left(self.run_dir)[0]

    @staticmethod
    def _left(folder: Path) -> tuple:
        """-> (pictures, other files) below ``folder``."""
        f = [p for p in folder.rglob("*") if p.is_symlink() or not p.is_dir()]
        n = sum(p.suffix.lower() in PICTURES for p in f)
        return n, len(f) - n

    # ------------------------------------------------------------------
    async def _up(self) -> tuple:
        """Server and model. -> (the synthetic scene, port, what failed or None)."""
        a, loop = self.a, asyncio.get_running_loop()
        syn = await loop.run_in_executor(None, synthetic, self.run_dir / "live" / "_synthetic", 2000)
        cfg = ServerConfig(out=self.run_dir / "live", method=a.method, runner=a.runner, device=a.device, truth=syn["truth"] if a.method.startswith("SYN-") else None,
                           weights=a.weights, settings=from_preset(a.preset, warm_start=3, late_policy=a.late_policy, late_frame_s=a.late_frame_s, **options.settings_kw(a, net=True)),
                           max_points=a.send_max_points, send_format=a.send_format, token=self.key, port=a.port, max_session_s=a.max_session_s,
                           max_frames=min(1500, int(a.max_session_s * 5)), uploads="maps" if a.repo else "none", mesh=not a.no_mesh, fine=not a.no_final, final_timeout_s=a.final_timeout_s, final_frames=a.final_frames, remake_timeout_s=a.remake_timeout_s, mesh_timeout_s=a.mesh_timeout_s, presets=options.session_presets(a, warm_start=3, late_policy=a.late_policy, late_frame_s=a.late_frame_s),
                           started_at=a.job_start or self.t0, price_per_h=a.price_per_h, app_dir=a.app, call_timeout_s=a.call_timeout, load_timeout_s=a.load_timeout, t2=a.t2, t2_after_s=a.t2_after_s, t2_piece_s=a.t2_piece_s,
                           t2_model=(a.t2_stub_model or STUB_MODEL) if a.t2 and a.device == "cpu" else None, accuracy=a.accuracy, accuracy_frames=a.accuracy_frames, accuracy_timeout_s=a.accuracy_timeout_s, **self._net())
        self.srv = LiveServer(cfg)
        self.srv.ends_at = a.hard_end or None  # known better after the self check
        port = await self.srv.start()
        t = time.monotonic()
        self.log(f"MODEL=loading ({a.method}, {a.runner}, {a.device})")
        while not self.srv.ready.is_set():
            if self.srv.load_error:
                self.log(f"MODEL=fail({self.srv.load_error})")
                self._tail(self.run_dir / "live" / "_work" / "resident_worker.log")
                return syn, port, "model"
            await asyncio.sleep(0.2)
        su = self.srv.caller.startup
        self.log(f"MODEL=ready ({time.monotonic() - t:.0f} s, load {su.get('load_s')} s, warm-up {su.get('warmup_s')} s, warm-up error {su.get('warmup_error')})")
        ws = cfg.settings.window
        self.log(f"ACCEL={accel_text(accel_report(ws.accel, [{'worker': c} for c in (su.get('accel_warmup') or {}).get('calls', [])], self.srv.caller.accel_off))}")
        t2 = "off" if not a.t2 else f"off({self.srv.refiner_error})" if self.srv.refiner is None else f"on({self.srv.refiner.ready.get('backend')}, warm-up {self.srv.refiner.ready.get('warmup_s') or 0:.0f} s{', warm-up error ' + str(self.srv.refiner.ready['warmup_error'])[:200] if self.srv.refiner.ready.get('warmup_error') else ''})"
        self.log(f"SETTINGS=window {ws.window} stride {ws.stride} preview {ws.preview or 'off'} preview_first {ws.preview_first or 'off'} late_policy {ws.late_policy} t2 {t2} accuracy {'on' if a.accuracy else 'off'} session_presets {'+'.join(self.srv.preset_names())} commit {self.srv.commit}")
        return syn, port, None

    async def _serve(self) -> str:
        a = self.a
        syn, port, bad = await self._up()
        if bad:
            return bad
        self._sink = asyncio.create_task(self._sessions())
        self.tunnel = LocalAddress(port) if a.public == "local" else Tunnel(a.cloudflared, port, self.log, self.run_dir / "logs" / "cloudflared.txt")
        for k in range(2):
            try:
                self.url = await self.tunnel.start()
            except TunnelError as exc:
                self.log(f"TUNNEL=fail({exc})")
                self.log("SELFCHECK=fail(tunnel: no public address)")
                return "tunnel"
            self.log(f"TUNNEL_URL={self.url} (no key yet: not for the phone)")
            why = await self._selfcheck(syn["frames"][: a.check_frames])
            if why is None:
                break
            self.log(f"SELFCHECK=fail({why})" + (" - new tunnel, second try" if k == 0 else ""))
            if self.tunnel.__class__ is Tunnel:
                for ln in list(self.tunnel.tail)[-12:]:
                    self.log(f"  cloudflared| {ln}")
            await self.tunnel.stop()
            if k:
                return "selfcheck"
            if self.tunnel.__class__ is Tunnel:
                self.tunnel.protocols = self.tunnel.protocols[::-1]
        await asyncio.wait_for(self.srv.results.join(), 60)  # the check's own numbers are written before phones are counted
        self.checked = self.told = True
        self._drop_synthetic()
        if a.minutes:
            self._tell()
            await self._upload()
        self.end = time.time() + a.minutes * 60
        if a.hard_end:
            self.end = min(self.end, a.hard_end)
        self.srv.ends_at = self.end
        if self.left() < MIN_LEFT_S and a.minutes:
            self.log(f"SERVER_END=no time left for phones ({self.left():.0f} s): the job timeout is too short for the preparation")
            return "time"
        if a.minutes:
            self.log(f"SERVER_END={time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(self.end))} UTC (in {self.left() / 60:.0f} min)")
            self.log(f"READY: send this to the phone: PHONE_URL={self.phone_url}")
        await self._watch()
        self.why_end = self.why_end or "time is up"
        return "ok"

    def _drop_synthetic(self) -> None:
        for d in (self.run_dir / "live" / "_synthetic").iterdir():  # the made-up scene: from here on only its poses are needed (stand-in method)
            if d.is_dir():
                shutil.rmtree(d, ignore_errors=True)

    def _tail(self, p: Path, n: int = 30) -> None:
        if p.is_file():
            for ln in p.read_text(encoding="utf-8", errors="replace").splitlines()[-n:]:
                self.log(f"  {p.name}| {ln[:300]}")

    # ------------------------------------------------------------------ self check
    async def _reach(self) -> Optional[str]:
        """Until the public address answers as THIS server (a new name needs some seconds). -> problem or None; sets ``addr``."""
        loop = asyncio.get_running_loop()
        end, why, tries = time.monotonic() + self.a.reach_s, "", 0
        if self.a.public != "local":
            await asyncio.sleep(5)  # asking for the name before it exists makes "unknown" stick in the DNS cache
        while True:
            tries += 1
            try:
                note = "local"
                if self.a.public != "local":
                    stage = "dns"
                    self.addr, note = await loop.run_in_executor(None, lookup, split_url(self.url)[0])
                stage = "https"
                h = await fetch_health(self.url, self.addr)
                if h.get("instance") != self.srv.instance:
                    raise OSError("the address leads to another server")
                self.log(f"  public address answers ({note}, try {tries})")
                return None
            except Exception as exc:  # noqa: BLE001 - every kind of network trouble is "not yet"
                new = f"{stage}: {type(exc).__name__}: {str(exc)[:200]}"
                if new != why:
                    self.log(f"  public address not yet reachable: {new}")
                why = new
            if self.tunnel.dead():
                return f"{why}; cloudflared ended"
            if time.monotonic() > end:
                return f"{why} (after {self.a.reach_s:.0f} s, {tries} tries)"
            await asyncio.sleep(3)

    async def _selfcheck(self, frames: list) -> Optional[str]:
        """A short session of the fake phone through the public address (wss). -> why it failed, or None."""
        why = await self._reach()
        if why:
            return why
        host, port, tls, key = split_url(self.phone_url)
        for k in range(3):
            ph = FakePhone(host, port, token=key, ssl=client_tls() if tls else None, addr=self.addr)
            try:
                rep = await asyncio.wait_for(ph.run(frames, timeout=self.a.check_timeout), self.a.check_timeout + 60)
                if "refused" in rep:
                    why = f"refused: {rep['refused'].get('code')} {rep['refused'].get('message', '')}"
                elif rep["final"].get("error"):
                    why = f"server: {rep['final']['error']}"
                elif rep["final"]["n_frames"] != len(frames) or not ph.map.pts:
                    why = f"server took {rep['final']['n_frames']}/{len(frames)} frames, {len(ph.map.pts)} map points came back"
                else:
                    f = rep["final"]
                    med = lambda d: "-" if not d else f"{d['median']:.0f}ms"  # noqa: E731
                    self.checks.append({"ok": True, "url_kind": self.a.public, "final": f, "clock": rep["sync"], "n_connects": rep["n_connects"], "map_points": len(ph.map.pts)})
                    self.log(f"SELFCHECK=ok frames={f['n_frames']} maps={len(rep['maps'])} points={len(ph.map.pts)} e2e_newest_median={med(f.get('total_newest_frame_ms'))} "
                             f"rtt_min={rep['sync'].get('rtt_min_ms') or 0:.0f}ms connections={rep['n_connects']} (inside the job, through {'the tunnel, wss' if tls else 'the LOCAL address, no tunnel'})")
                    return None
                why = f"session: {why}"
            except (WsClosed, OSError, asyncio.TimeoutError) as exc:
                why = f"wss: {type(exc).__name__}: {str(exc)[:200]} (frames sent {ph.acks and ph.acks[-1]['seq'] + 1 or 0}, connected {ph.n_connects}x)"
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc()
                why = f"fake phone: {type(exc).__name__}: {str(exc)[:200]}"
            finally:
                if ph.ws is not None:
                    ph.ws.abort()
            self.checks.append({"ok": False, "why": why})
            self.log(f"  self check try {k + 1}/3: {why}")
            s = self.srv.session
            if s is not None:  # do not leave a half session in the way
                s.stopped_by = s.stopped_by or "selfcheck"
                s.src.close()
                await asyncio.wait({asyncio.create_task(s.done.wait())}, timeout=60)
            await asyncio.sleep(2)
        return why

    # ------------------------------------------------------------------ while phones film
    async def _watch(self) -> None:
        bad, last_note, last_probe = 0, time.monotonic(), time.monotonic()
        while self.left() > 0:
            await asyncio.sleep(min(1.0, max(0.05, self.left())))
            if self.left() < MIN_LEFT_S and not self.srv.closing:
                self.srv.closing = True
                self.log("SERVER_END=less than a minute left: no new sessions")
            s = self.srv.session
            now = time.monotonic()
            if s is not None and s.ws is not None:
                bad, last_probe = 0, now  # a phone is connected: the tunnel works
            elif not self.tunnel.dead() and now - last_probe > 30:
                last_probe = now
                try:
                    await fetch_health(self.url, self.addr)
                    bad = 0
                    if not self.told:
                        self.told = True
                        self._tell()
                except Exception as exc:  # noqa: BLE001
                    bad += 1
                    self.log(f"TUNNEL=no answer through the public address ({bad}/3: {type(exc).__name__}: {str(exc)[:120]})")
            if self.tunnel.dead() or bad >= 3:
                self.log("TUNNEL=lost: starting a new one (the address changes)")
                await self.tunnel.stop()
                try:
                    self.url = await self.tunnel.start()
                except TunnelError as exc:
                    self.log(f"TUNNEL=fail({exc})")
                    raise RuntimeError("the tunnel could not be restarted") from None
                self.log(f"TUNNEL_URL={self.url} (no key yet: not for the phone)")
                why = await self._reach()
                self.log("TUNNEL=new address " + ("answers" if why is None else f"does not answer: {why}"))
                self.told = why is None
                if self.told:
                    self._tell()
                bad, last_note, last_probe = 0, time.monotonic(), time.monotonic()
            elif s is None and now - last_note > 60:
                last_note = now
                self.log(f"WAITING: {self.left() / 60:.0f} min left, sessions={self.n}, refused={json.dumps(self.srv.counts)}" + (f" PHONE_URL={self.phone_url}" if self.told else ""))

    async def _sessions(self) -> None:
        """Numbers of every finished session -> upload folder; its photos are deleted, then the upload (QA L-007 L1)."""
        while True:
            sess, res = await self.srv.results.get()
            try:
                await self._one(sess, res)
            except Exception as exc:  # noqa: BLE001 - the next session must still work
                traceback.print_exc()
                self.log(f"SESSION: writing the numbers failed ({type(exc).__name__}: {exc})")
            finally:
                shutil.rmtree(sess.rec.dir, ignore_errors=True)  # the photos
                sess.state = sess.snap = None
                try:
                    await asyncio.wait_for(sess.cleaned.wait(), 30)  # the server deletes the work files, before the next session starts
                except asyncio.TimeoutError:
                    pass
                photos, other = self._left(sess.rec.dir)
                self.log(f"{'SESSION ' + str(self.n) if self.checked else 'SELFCHECK SESSION'} disk: photos_left={photos} "
                         f"derived_left={'unknown(a call is still running)' if sess.derived_left is None else sess.derived_left + other}")
                if sess.rec.dir.exists():
                    self.log(f"PHOTOS=not deleted yet ({sess.rec.dir.name}): tried again at the end")
            try:
                if self.checked:
                    await self._upload()
            except Exception as exc:  # noqa: BLE001
                self.log(f"UPLOAD=fail({type(exc).__name__}: {str(exc)[:200]})")
            finally:
                self.srv.results.task_done()

    async def _one(self, sess, res: dict) -> None:
        if not self.checked:
            name = "SELFCHECK SESSION"
            dst = self.public / "selfcheck"
            shutil.rmtree(dst, ignore_errors=True)
        else:
            self.n += 1
            name, dst = f"SESSION {self.n}", self.public / f"session_{self.n:02d}"
        if "source" not in res:
            self.log(f"{name}: saving failed: {res.get('error')}")
            return
        if res.get("stopped_by") == "cancel":
            return self.log(f"{name}: cancelled by the client after {res['source']['released']} frames: nothing of it is kept")
        self.log(session_line(name, res))
        self.log(parts_line(name, res))
        for ln in (keyframes_line(name, res), first_line(name, res), t2_line(name, res, self.srv.refiner_error), accuracy.line(name, res["accuracy"]) if res.get("accuracy") else None, final_line(name, res), mesh_line(name, res)):
            if ln:
                self.log(ln)
        if self.checked:
            self.lines.append({"n": self.n, "session_id": res["session_id"], **newest_numbers(res.get("latency") or {}), "frames": res["source"]["released"], "error": res.get("error"),
                               "t2": (res.get("t2_segments") or {}).get("summary"), "live_vs_batch": {k: ((res.get("accuracy") or {}).get("trajectory") or {}).get(k) for k in ("ate_pct", "are_deg")}})
        await asyncio.get_running_loop().run_in_executor(None, write_public, dst, sess, res)

    # ------------------------------------------------------------------ upload, end
    def _status(self, state: str) -> None:
        self.public.mkdir(parents=True, exist_ok=True)
        (self.public / "serve_status.json").write_text(json.dumps(short_text(_clean({
            "schema": "live-serve/0.1", "tag": self.a.tag, "mode": self.a.mode, "method": self.a.method, "state": state, "why_end": self.why_end, "public": self.a.public,
            "seconds": time.time() - self.t0, "sessions": self.lines, "selfcheck": self.checks, "refused": self.srv.counts if self.srv else None,
            "photos": "not in this folder; deleted on the server after each session"})), indent=1, ensure_ascii=False), encoding="utf-8")

    async def _upload(self, state: str = "running") -> None:
        async with self.upload_lock:
            self._status(state)
            cmd = [sys.executable, "-m", "tools.open_data.serve_upload", "--folder", str(self.public), "--tag", self.a.tag]
            cmd += ["--repo", self.a.repo] if self.a.repo else ["--dry"]
            p = await asyncio.create_subprocess_exec(*cmd, cwd=str(REPO), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            try:
                out, _ = await asyncio.wait_for(p.communicate(), self.a.upload_timeout)
            except asyncio.TimeoutError:
                p.kill()
                await p.wait()
                self.log(f"UPLOAD=fail(longer than {self.a.upload_timeout:.0f} s; tried again with the next one)")
                return
            except asyncio.CancelledError:
                p.kill()
                await p.wait()
                raise
            last = (out.decode("utf-8", "replace").strip().splitlines() or ["no output"])
            self.log(f"UPLOAD={'ok' if p.returncode == 0 else 'fail'}({last[-1][:300]})")

    async def _shutdown(self, state: str) -> None:
        if self.srv is not None:
            s = self.srv.session
            if s is not None:
                self.log("SERVER_END=a session is still running: ending it with the frames received so far")
            try:
                await asyncio.wait_for(self.srv.stop(), 150)
            except (asyncio.TimeoutError, AttributeError) as exc:
                self.log(f"SERVER_END=the server did not stop cleanly ({type(exc).__name__})")
            if getattr(self, "_sink", None):
                try:
                    await asyncio.wait_for(self.srv.results.join(), 60)
                except asyncio.TimeoutError:
                    self.log("SERVER_END=the last session's numbers took too long")
                self._sink.cancel()
        if self.tunnel is not None:
            await self.tunnel.stop()
        await self._upload(state)


def parse_args(argv=None):
    ap = argparse.ArgumentParser(prog="python3 -m live.net.serve")
    ap.add_argument("--mode", required=True, choices=("cpu", "gpu"), help="cpu = synthetic stand-in: the 3D is not the camera's; gpu = a real model")
    ap.add_argument("--run", required=True, type=Path)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--repo", help="private dataset repo for the numbers; without it nothing is uploaded")
    ap.add_argument("--minutes", type=float, default=10.0, help="time for phones after the self check; 0 = self check only")
    ap.add_argument("--hard-end", type=float, default=0.0, help="unix time after which nothing runs any more (before the platform's timeout)")
    ap.add_argument("--public", default="cloudflared", choices=("cloudflared", "local"))
    ap.add_argument("--cloudflared", default="cloudflared")
    ap.add_argument("--method")
    ap.add_argument("--device")
    ap.add_argument("--runner", default="resident", choices=("resident", "inproc"))
    ap.add_argument("--weights")
    ap.add_argument("--preset", default="preview")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--session-presets", default=options.SESSION_PRESETS, help="presets a session may choose in its hello besides --preset, joined with commas; empty = none")
    ap.add_argument("--price-per-h", type=float, help="USD, for the estimate in GET /api/server")
    ap.add_argument("--job-start", type=float, default=0.0, help="unix time since when the machine costs money; default: now")
    ap.add_argument("--app", type=Path, default=APP, help="folder of the front end, served at /app/ (default: live/app, if it is there)")
    ap.add_argument("--max-session-s", type=float, default=300.0)
    ap.add_argument("--t2", action="store_true", help="refine finished segments while no frame waits")
    ap.add_argument("--t2-after-s", type=float, default=30.0, help="after the phone stopped, refine what is left for at most this long")
    ap.add_argument("--t2-piece-s", type=float, default=1.0, help="while somebody films: a refinement piece without an answer for this long is given up and T2 is off for that session")
    ap.add_argument("--t2-stub-model", help="cpu only: setup_s,ms_per_step,finish_s of the stand-in")
    ap.add_argument("--no-final", action="store_true", help="sessions cannot ask for the calculation after the session, the finer mesh and the material (L-012)")
    ap.add_argument("--final-timeout-s", type=float, default=180.0), ap.add_argument("--final-frames", type=int, default=60, help="frames in one call of the calculation after the session")
    ap.add_argument("--remake-timeout-s", type=float, default=420.0)
    ap.add_argument("--no-mesh", action="store_true", help="sessions cannot ask for a mesh (options.mesh)")
    ap.add_argument("--mesh-timeout-s", type=float, default=60.0, help="a mesh that takes longer is given up")
    ap.add_argument("--accuracy", action="store_true", help="at the end of a session: live against one batch call on the same frames, then the photos are deleted (live.accuracy)")
    ap.add_argument("--accuracy-frames", type=int, default=60, help="most keyframes in that call; more: an even sample")
    ap.add_argument("--accuracy-timeout-s", type=float, default=60.0)
    ap.add_argument("--check-frames", type=int, default=24)
    ap.add_argument("--check-timeout", type=float, default=180.0)
    ap.add_argument("--reach-s", type=float, default=150.0)
    ap.add_argument("--upload-timeout", type=float, default=180.0)
    ap.add_argument("--call-timeout", type=float, default=300.0)
    ap.add_argument("--load-timeout", type=float, default=600.0)
    ap.add_argument("--late-policy", default="wait", choices=("wait", "drop"), help="when the windows cannot keep up: wait = queue them all (nothing is lost, the delay "
                    "grows while the load is above 1), drop = go on with the newest keyframes; frames that only a transport stall delayed are kept in both")
    ap.add_argument("--late-frame-s", type=float, default=5.0, help="drop: a frame this much older than now is not used; generous because a slow uplink is not a slow server")
    options.add(ap, net=True)
    a = ap.parse_args(argv)
    a.method = a.method or ("SYN-PTS" if a.mode == "cpu" else "FF-MA")
    a.device = a.device or ("cpu" if a.mode == "cpu" else "cuda")
    try:
        allowed_origins(os.environ.get("LIVE_ORIGINS", ""))  # a typing mistake is told before anything is started and paid for
    except ValueError as exc:
        ap.error(str(exc))
    return a


def main(argv=None) -> int:
    async def go():
        return await Serve(parse_args(argv)).main()

    return asyncio.run(go())


if __name__ == "__main__":
    sys.exit(main())
