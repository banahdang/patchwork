"""S-001: switching the GPU Space on and off from the entrance. Standard library only.

``Hub`` is the only place that talks to Hugging Face (paths and fields as in ``huggingface_hub`` 2.8.0: POST /api/spaces/<id>/restart, /pause,
/sleeptime {"seconds"}, GET /runtime -> stage, hardware {current, requested}, gcTimeout). ``GpuSwitch`` is what ``/api/gpu`` answers with.

What may start the GPU, and so cost money: ``GpuSwitch.on``, called for a POST with the key and ``confirm: true``. Nothing else calls ``restart``.
What stops it: ``off``; the GPU server itself (live.net.space: not used, or on for too long); and ``watch`` here, which pauses a Space that
 - fell asleep: a sleeping Space is woken by any visitor, also by a search engine; a paused one only by its owner,
 - has been on for longer than the longest time, or starts for too long.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import urllib.error
import urllib.request
from typing import Optional

ENDPOINT = "https://huggingface.co"
SPACE_RE = re.compile(r"[A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*")
# SLEEPING is not in huggingface_hub's list (STOPPED is): both are read as asleep
STATES = {"PAUSED": "off", "SLEEPING": "sleeping", "STOPPED": "sleeping", "BUILDING": "building", "APP_STARTING": "starting", "RUNNING_APP_STARTING": "starting",
          "RUNNING_BUILDING": "starting", "RUNNING": "on", "BUILD_ERROR": "error", "RUNTIME_ERROR": "error", "CONFIG_ERROR": "error", "NO_APP_FILE": "error", "DELETING": "error"}
BILLED = {"starting", "on"}  # the documentation: billed while Starting or Running, not while building, paused or asleep


class HubError(RuntimeError):
    def __init__(self, status: int, text: str = ""):
        super().__init__(f"{status or 'no answer'} {text}".strip())
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # the token never follows a redirect to another address
        return None


class Hub:
    def __init__(self, space: str, token: Optional[str], endpoint: str = ENDPOINT, timeout: float = 20.0):
        if not SPACE_RE.fullmatch(space or ""):
            raise ValueError("a Space is written as owner/name")
        local = re.fullmatch(r"http://(127\.0\.0\.1|localhost)(:\d+)?", endpoint)
        if not local and not endpoint.startswith("https://"):
            raise ValueError("the Hub is only asked over https")
        self.space, self.timeout, self._token, self._base = space, timeout, token, f"{endpoint}/api/spaces/{space}"
        self._open = urllib.request.build_opener(_NoRedirect(), *([urllib.request.ProxyHandler({})] if local else [])).open

    def _call(self, verb: str, path: str, body: Optional[dict] = None) -> dict:
        h = {"Accept": "application/json", "User-Agent": "live-switch/1"}
        if self._token:
            h["Authorization"] = f"Bearer {self._token}"
        data = None if verb == "GET" else json.dumps(body or {}).encode()
        if data is not None:
            h["Content-Type"] = "application/json"
        try:
            with self._open(urllib.request.Request(f"{self._base}/{path}", data=data, headers=h, method=verb), timeout=self.timeout) as r:
                o = json.loads(r.read(2 ** 20) or b"{}")
                return o if isinstance(o, dict) else {}
        except urllib.error.HTTPError as exc:
            raise HubError(exc.code) from None  # not its text: nothing of the request may come back in an answer or a log
        except (OSError, ValueError) as exc:
            raise HubError(0, type(exc).__name__) from None

    async def _do(self, *a) -> dict:
        return await asyncio.get_running_loop().run_in_executor(None, self._call, *a)

    @staticmethod
    def _runtime(o: dict) -> dict:
        hw = o.get("hardware") if isinstance(o.get("hardware"), dict) else {}
        s = o.get("gcTimeout")
        return {"stage": str(o.get("stage") or "")[:40], "hardware": hw.get("requested") or hw.get("current"), "sleep_s": s if isinstance(s, (int, float)) else None}

    async def runtime(self) -> dict:
        return self._runtime(await self._do("GET", "runtime"))

    async def restart(self) -> dict:
        return self._runtime(await self._do("POST", "restart"))

    async def pause(self) -> dict:
        return self._runtime(await self._do("POST", "pause"))

    async def sleep_after(self, seconds: int) -> dict:
        return self._runtime(await self._do("POST", "sleeptime", {"seconds": seconds}))


def space_url(space: str) -> str:
    """owner/name -> its own address (documented form <owner>-<name>.hf.space). Other names than letters, digits and '-': say it with LIVE_GPU_URL."""
    return f"https://{re.sub(r'[^a-z0-9]+', '-', space.lower()).strip('-')}.hf.space"


WHY = {0: "Hugging Face에 닿지 않습니다", 401: "Hugging Face 토큰이 틀리거나 끝났습니다", 402: "Hugging Face 크레딧이나 요금제가 부족합니다", 403: "Hugging Face 토큰에 이 Space를 켜고 끌 권한이 없습니다",
       404: "GPU Space를 찾지 못했습니다(이름이 다르거나 토큰에 권한이 없음)", 429: "Hugging Face가 요청이 많다며 거절했습니다"}


def why(exc: HubError) -> str:
    return WHY.get(exc.status, f"Hugging Face가 {exc.status}(으)로 답했습니다")


class GpuSwitch:
    def __init__(self, hub: Hub, url: str, can: bool, price_per_h: float = 1.80, hardware: str = "l40sx1", idle_min: float = 10.0, max_min: float = 60.0, start_min: float = 25.0, log=print, clock=time.time):
        self.hub, self.url, self.can, self.log, self.clock = hub, url, can, log, clock
        self.price, self.hardware, self.idle_min, self.max_min, self.start_min = price_per_h, hardware, idle_min, max_min, start_min
        self.lock = asyncio.Lock()
        self.rt: Optional[dict] = None
        self.at = 0.0  # when ``rt`` was asked
        self.error: Optional[str] = None
        self.asked: Optional[float] = None  # a start was asked for and the Hub does not show it yet
        self.billed: Optional[float] = None  # since when this server has seen it cost money
        self.starting: Optional[float] = None

    # ------------------------------------------------------------------ what is it doing
    def _state(self) -> str:
        if self.rt is None:
            return "unknown"
        s = STATES.get(self.rt["stage"], "unknown")
        return "asked" if self.asked is not None and s in ("off", "sleeping", "error") else s

    def _take(self, rt: dict) -> None:
        now, self.rt, self.error = self.clock(), rt, None
        self.at, s = now, STATES.get(rt["stage"], "unknown")
        if self.asked is not None and (s not in ("off", "sleeping", "error") or now - self.asked > 120):
            self.asked = None
        self.billed = (self.billed or now) if s in BILLED else None
        self.starting = (self.starting or now) if s == "starting" else None

    async def _look(self, max_age: float = 3.0) -> None:
        if self.rt is not None and self.error is None and 0 <= self.clock() - self.at < max_age:
            return
        try:
            self._take(await self.hub.runtime())
        except HubError as exc:
            self.error, self.at = why(exc), self.clock()

    def _say(self, message: Optional[str] = None) -> dict:
        now, s = self.clock(), self._state()
        up = None if self.billed is None else now - self.billed
        return {"state": s, "stage": (self.rt or {}).get("stage"), "known": self.error is None, "message": message or self.error, "space": self.hub.space, "url": self.url, "can_switch": self.can,
                "billed": s in BILLED if s != "unknown" else None, "billed_s": up, "spent_usd": None if up is None else self.price * up / 3600.0, "spent_is": "estimate: price x time this server has seen it on, not the bill",
                "price_per_h": self.price, "hardware": self.hardware, "idle_min": self.idle_min, "max_min": self.max_min}

    async def status(self) -> dict:
        async with self.lock:
            await self._look()
            return self._say()

    # ------------------------------------------------------------------ on, off
    async def on(self) -> tuple:
        """-> (HTTP status, answer). Never restarts a Space that is already on its way: that would end a running session."""
        async with self.lock:
            if not self.can:
                return 503, {**self._say(), "code": "no_token", "message": "이 입구 서버에 GPU를 켤 토큰이 없습니다"}
            await self._look(0.0)
            if self.error:
                return 502, {**self._say(), "code": "hub"}
            s = self._state()
            if s in ("on", "starting", "building", "asked"):
                return 200, self._say()
            hw = self.rt["hardware"]
            if hw and hw != self.hardware:
                return 409, {**self._say(), "code": "hardware", "message": f"GPU Space의 장비가 {str(hw)[:40]}입니다. 정해 둔 {self.hardware}이(가) 아니라 켜지 않았습니다"}
            try:
                await self._sleep_time()
                self.asked = self.clock()
                rt = await self.hub.restart()
            except HubError as exc:
                if exc.status:  # refused. No answer at all: it may have started, so ``watch`` keeps looking
                    self.asked = None
                return 502, {**self._say(why(exc)), "code": "hub"}
            self._take(rt)
            self.log("GPU=on (asked for with the button)")
            return 200, self._say()

    async def _sleep_time(self) -> None:
        """The net below everything else must be there before it is switched on: asleep after a while without visitors."""
        want, has = int(self.idle_min * 60), self.rt["sleep_s"]
        if has is not None and 0 < has <= max(want, 3600):
            return
        for s in (want, 900, 3600):  # which values are allowed is not documented
            try:
                await self.hub.sleep_after(s)
                return self.log(f"GPU=sleep time set to {s} s")
            except HubError as exc:
                if exc.status != 400 or s == 3600:
                    raise

    async def off(self) -> tuple:
        async with self.lock:
            return await self._pause("the button")

    async def _pause(self, by: str) -> tuple:
        if not self.can:
            return 503, {**self._say(), "code": "no_token", "message": "이 입구 서버에 GPU를 끌 토큰이 없습니다"}
        try:
            rt = await self.hub.pause()
        except HubError as exc:
            self.log(f"GPU=NOT paused ({by}: {exc})")
            return 502, {**self._say(why(exc) + ". Hugging Face 화면에서 직접 일시정지(Pause)하세요"), "code": "hub"}
        self.asked = None
        self._take(rt)
        self.log(f"GPU=paused ({by})")
        return 200, self._say()

    # ------------------------------------------------------------------ the watch: may pause, never starts
    async def step(self) -> float:
        """One look. -> seconds until the next one."""
        async with self.lock:
            await self._look(0.0)
            if self.error:
                return 60.0
            now, s = self.clock(), self._state()
            if self.can and s == "sleeping":
                await self._pause("asleep: a visitor would wake it")
            elif self.can and self.billed is not None and now - self.billed > 60 * self.max_min + 300:
                await self._pause(f"on for longer than {self.max_min:.0f} min")
            elif self.can and self.starting is not None and now - self.starting > 60 * self.start_min:
                await self._pause(f"starting for longer than {self.start_min:.0f} min")
            return 30.0 if self._state() not in ("off", "error") else 300.0

    async def watch(self) -> None:
        while True:
            try:
                wait = await self.step()
            except Exception as exc:  # noqa: BLE001 - the watch goes on
                self.log(f"GPU=watch problem({type(exc).__name__})")
                wait = 60.0
            end = time.monotonic() + wait
            while time.monotonic() < end and not (wait > 30 and self.asked is not None):  # just switched on: look more often
                await asyncio.sleep(1.0)
