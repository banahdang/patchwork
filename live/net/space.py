"""S-001: the live server inside a Hugging Face Docker Space: one fixed address and port, a fixed key, no tunnel.

    LIVE_ROLE=entrance LIVE_KEY=... python3 -m live.net.space        # free CPU: the page, the test model, the switch for the GPU
    LIVE_ROLE=engine LIVE_ENGINE=FF-MA LIVE_KEY=... python3 -m live.net.space   # GPU: pauses itself

Settings come from the environment (Space variables and secrets):

    LIVE_KEY             secret, both Spaces, the same value. At least 16 of A-Z a-z 0-9 _ -. Missing or short: the server does not start. A key made
                         here would only be known from the log, and a server without one would let every visitor spend money.
    LIVE_HUB_TOKEN       secret. Lets the entrance switch the GPU Space on and off, and the GPU Space pause itself. Without it the button is
                         off, and the GPU Space ends only by its sleep time.
    LIVE_ROLE            entrance (default) | engine
    LIVE_ENGINE          SYN (default; CPU, a made-up building) | FF-MA
    LIVE_GPU_SPACE       entrance: owner/name of the GPU Space. Not set: no switch
    LIVE_GPU_URL         entrance: its address, if it is not https://<owner>-<name>.hf.space
    LIVE_ENTRANCE        engine: https address of the entrance; its page may read the answers of this server
    LIVE_ORIGINS         addresses of other pages that may read the answers, joined with commas (live.net.serve): the front end at a fixed address
    LIVE_IDLE_MIN=10     LIVE_MAX_MIN=60     LIVE_PRICE_PER_H=1.80     LIVE_GPU_HARDWARE=l40sx1
    LIVE_SERVE_ARGS      more options of live.net.serve, e.g. "--preview 4 --t2"
    PORT=7860            LIVE_RUN=<folder on the local disk>   LIVE_HUB_ENDPOINT (tests)

Nothing is uploaded, and what a session leaves on the disk is deleted when it ends, numbers and point maps too. Key and token are never printed, and
the worker processes do not get them.
"""

from __future__ import annotations

import asyncio
import os
import re
import shlex
import shutil
import sys
import tempfile
import time
from pathlib import Path

from live.net.gpu import ENDPOINT, GpuSwitch, Hub, HubError, space_url
from live.net.serve import CONTROL, LocalAddress, Serve, allowed_origins, parse_args

KEY_RE = re.compile(r"[A-Za-z0-9_-]{16,200}")
EXIT_SETTINGS, EXIT_NOT_PAUSED = 2, 7
ORIGIN_RE = re.compile(r"https://[a-z0-9.-]+|http://(127\.0\.0\.1|localhost):\d+")


class Settings:
    def __init__(self, env: dict):
        g = lambda k, d="": (env.get(k) or d).strip()  # noqa: E731
        self.key, self.token = g("LIVE_KEY"), g("LIVE_HUB_TOKEN") or None
        if not KEY_RE.fullmatch(self.key):
            raise ValueError("LIVE_KEY: set it as a Space secret, at least 16 characters out of A-Z a-z 0-9 _ - (the server does not start without it)")
        self.role, self.engine = g("LIVE_ROLE", "entrance"), g("LIVE_ENGINE", "SYN")
        if self.role not in ("entrance", "engine"):
            raise ValueError("LIVE_ROLE: entrance or engine")
        if self.engine not in ("SYN", "FF-MA"):
            raise ValueError("LIVE_ENGINE: SYN or FF-MA")
        num = {}
        for k, d, lo, hi in (("LIVE_IDLE_MIN", 10, 0.01, 120), ("LIVE_MAX_MIN", 60, 0.01, 480), ("LIVE_PRICE_PER_H", 1.80, 0, 100), ("PORT", 7860, 0, 65535)):
            try:
                num[k] = float(g(k, str(d)))
            except ValueError:
                num[k] = -1.0
            if not lo <= num[k] <= hi:  # also a value that is no number: money settings are never guessed
                raise ValueError(f"{k}: a number from {lo} to {hi}")
        self.idle_s, self.max_s, self.price, self.port = 60 * num["LIVE_IDLE_MIN"], 60 * num["LIVE_MAX_MIN"], num["LIVE_PRICE_PER_H"], int(num["PORT"])
        self.hardware, self.args, self.endpoint = g("LIVE_GPU_HARDWARE", "l40sx1"), shlex.split(g("LIVE_SERVE_ARGS")), g("LIVE_HUB_ENDPOINT", ENDPOINT)
        self.gpu_space = g("LIVE_GPU_SPACE") if self.role == "entrance" else ""
        self.gpu_url = (g("LIVE_GPU_URL") or (space_url(self.gpu_space) if self.gpu_space else "")).rstrip("/")
        self.entrance = g("LIVE_ENTRANCE").rstrip("/")
        self.origins = allowed_origins(g("LIVE_ORIGINS"))  # F-005: pages at other addresses that may read the answers
        self.own_space = g("SPACE_ID") or g("HF_SPACE_ID")
        self.host = (g("SPACE_HOST") or g("HF_SPACE_HOST")).split(",")[0]
        for k, v in (("LIVE_GPU_URL", self.gpu_url), ("LIVE_ENTRANCE", self.entrance)):
            if v and not ORIGIN_RE.fullmatch(v):
                raise ValueError(f"{k}: https://<name>, without a path")
        self.run = Path(g("LIVE_RUN") or tempfile.mkdtemp(prefix="live_space_"))


class SafeLog:
    """The log of a Space: neither key nor token in it, whatever a line says."""

    def __init__(self, *hidden):
        self.hidden = [h for h in hidden if h]

    def __call__(self, text: str) -> None:
        for h in self.hidden:
            text = text.replace(h, "<hidden>")
        print(CONTROL.sub("", text), flush=True)


class SpaceServe(Serve):
    def __init__(self, s: Settings):
        self.s, self.log_ = s, SafeLog(s.key, s.token)
        gpu = s.engine != "SYN"
        argv = ["--mode", "gpu" if gpu else "cpu", "--run", str(s.run), "--tag", "space", "--public", "local", "--port", str(s.port)]
        a = parse_args(argv + (["--method", s.engine] if gpu else []) + (["--price-per-h", str(s.price)] if s.role == "engine" else []) + s.args)
        a.repo = None  # nothing leaves this machine
        super().__init__(a)
        self.hub = Hub(s.own_space, s.token, s.endpoint) if s.role == "engine" and s.token and s.own_space else None
        self.switch = GpuSwitch(Hub(s.gpu_space, s.token, s.endpoint), s.gpu_url, bool(s.token), s.price, s.hardware, s.idle_s / 60, s.max_s / 60, log=self.log_) if s.gpu_space else None
        if self.hub:
            a.hard_end = self.t0 + s.max_s  # also when the model or the self check hangs

    def _new_key(self) -> str:
        return self.s.key

    def _new_log(self):
        return self.log_

    def _net(self) -> dict:
        s = self.s
        return {"host": "0.0.0.0", "root_to_app": True, "shared_address": True, "max_pending_client": 16, "space": s.role, "switch": self.switch, "framed_by": "'self' https://huggingface.co",
                "connect": (s.gpu_url,) if s.gpu_url else (), "origins": tuple(dict.fromkeys(((s.entrance,) if s.entrance else ()) + s.origins))}

    # ------------------------------------------------------------------ nothing is kept, nothing is uploaded
    async def _upload(self, state: str = "running") -> None:
        shutil.rmtree(self.public, ignore_errors=True)

    # ------------------------------------------------------------------ the run
    async def _serve(self) -> str:
        s = self.s
        self.log(f"SPACE=starting role={s.role} engine={s.engine} port={s.port} switch={'on' if self.switch and s.token else 'no token' if self.switch else 'no'} pauses_itself={'yes' if self.hub else 'no'}")
        if s.role == "engine" and not self.hub:
            self.log("SPACE=no LIVE_HUB_TOKEN: this server cannot pause itself. Set the sleep time of the Space, or it runs and costs until somebody stops it")
        if self.switch:
            self._watching = asyncio.create_task(self.switch.watch())
        syn, port, bad = await self._up()
        if bad and s.role == "engine":
            return bad  # and then paused: a machine without a model only costs money
        self._sink = asyncio.create_task(self._sessions())
        if s.role == "engine":
            self.tunnel = LocalAddress(port)
            self.url = await self.tunnel.start()
            why = await self._selfcheck(syn["frames"][: self.a.check_frames])
            if why is not None:
                self.log(f"SELFCHECK=fail({why})")
                return "selfcheck"
            await asyncio.wait_for(self.srv.results.join(), 60)
        self.checked = True
        self._drop_synthetic()
        self.srv.last_used = time.time()
        if self.hub:
            self.srv.ends_at = min(self.a.hard_end, self.srv.last_used + s.idle_s)
        self.log(f"SPACE=ready{' https://' + s.host + '/' if s.host else ''}" + (" WITHOUT a model: the page and the switch still work" if bad else ""))
        await self._until_unused()
        return "ok"

    async def _until_unused(self) -> None:
        """The entrance and a server that cannot pause itself: for ever (SIGTERM ends them)."""
        while True:
            if not self.hub:
                await asyncio.sleep(3600)
                continue
            now, busy, hard = time.time(), self.srv.session is not None, self.a.hard_end
            rest = self.srv.last_used + self.s.idle_s
            self.srv.ends_at = hard if busy else min(hard, rest)
            if hard - now < 60:
                self.srv.closing = True  # no new session shortly before the end
            if now >= hard or (not busy and now >= rest):
                self.srv.closing = True
                self.why_end = f"on for {self.s.max_s / 60:.0f} min, the longest time" if now >= hard else f"not used for {self.s.idle_s / 60:.0f} min"
                return
            await asyncio.sleep(0.5)

    async def main(self) -> int:
        code = await super().main()
        if getattr(self, "_watching", None):
            self._watching.cancel()
        if self.hub and not (self.why_end or "").startswith("signal"):  # a signal: the platform or a person is already ending it
            return await self._pause_self(code)
        return code

    async def _pause_self(self, code: int) -> int:
        for k in range(3):
            try:
                await self.hub.pause()
                self.log("SPACE=paused itself: no cost from here on, nobody's visit starts it again")
                try:
                    await asyncio.wait_for(self.stop.wait(), 120)  # the platform ends this program
                except asyncio.TimeoutError:
                    pass
                return code
            except HubError as exc:
                self.log(f"SPACE=NOT paused (try {k + 1}/3: {exc})")
                await asyncio.sleep(5 * (k + 1))
        self.log("SPACE=could not pause itself: ending the program, a Space that fails is suspended and no longer billed (Hugging Face documentation)")
        return EXIT_NOT_PAUSED


def main() -> int:
    try:
        s = Settings(dict(os.environ))
        for k in ("LIVE_KEY", "LIVE_HUB_TOKEN"):  # not for the worker processes
            os.environ.pop(k, None)
        serve = SpaceServe(s)
    except ValueError as exc:
        print(f"SPACE=not started: {exc}", flush=True)
        return EXIT_SETTINGS

    async def go():
        return await serve.main()

    return asyncio.run(go())


if __name__ == "__main__":
    sys.exit(main())
