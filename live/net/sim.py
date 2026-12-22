"""A bad network on localhost: TCP proxy with delay, jitter, bandwidth and loss per direction (tests, L-006).

Model per direction (one FIFO link, order kept, as TCP delivers):

    start  = max(now, link free);  link free = start + bytes / bandwidth
    arrive = max(link free + delay + jitter + (lost ? rto : 0), previous arrival)

Loss is what a TCP user sees of it: the segment comes again after ``rto_ms`` and holds back everything behind it.
Frames that never arrive or change order are the fake phone's job (``fake_phone.py``). Seeded.
"""

from __future__ import annotations

import asyncio
import random
from dataclasses import asdict, dataclass

MSS = 1400


@dataclass(frozen=True)
class Link:
    delay_ms: float = 0.0  # one way
    jitter_ms: float = 0.0  # uniform 0..jitter added
    mbps: float = 0.0  # 0 = unlimited
    loss: float = 0.0  # per segment of 1400 bytes
    rto_ms: float = 250.0


class BadNetwork:
    def __init__(self, port: int, up: Link = Link(), down: Link = Link(), host: str = "127.0.0.1", seed: int = 0):
        self.target, self.up, self.down, self.rng = (host, port), up, down, random.Random(seed)
        self.server = None
        self.port = 0
        self._writers: set = set()
        self.n_connections = self.n_lost = 0

    async def start(self) -> int:
        self.server = await asyncio.start_server(self._client, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self.port

    async def stop(self) -> None:
        self.server.close()
        self.cut()

    def cut(self) -> None:
        """Drop every open connection at once (the phone loses the network)."""
        for w in list(self._writers):
            if w.transport:
                w.transport.abort()

    async def _client(self, r, w) -> None:
        self.n_connections += 1
        try:
            r2, w2 = await asyncio.open_connection(*self.target)
        except OSError:
            w.close()
            return
        self._writers |= {w, w2}
        try:
            await asyncio.gather(self._pump(r, w2, self.up), self._pump(r2, w, self.down))
        finally:
            for x in (w, w2):
                self._writers.discard(x)
                x.close()

    async def _pump(self, r, w, link: Link) -> None:
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue()

        async def deliver():
            while True:
                at, data = await q.get()
                if at > loop.time():
                    await asyncio.sleep(at - loop.time())
                if data is None:
                    if w.can_write_eof():
                        w.write_eof()
                    return
                w.write(data)
                await w.drain()

        task = asyncio.create_task(deliver())
        free = last = 0.0
        try:
            while not task.done():
                data = await r.read(16 * 1024)
                now = loop.time()
                free = max(now, free) + (len(data) * 8 / (link.mbps * 1e6) if link.mbps else 0.0)
                at = free + (link.delay_ms + self.rng.uniform(0, link.jitter_ms)) / 1000.0
                if link.loss and data and self.rng.random() < 1.0 - (1.0 - link.loss) ** (1 + len(data) // MSS):
                    at += link.rto_ms / 1000.0
                    self.n_lost += 1
                last = max(at, last)
                q.put_nowait((last, data or None))
                if not data:
                    break
            await task
        except (ConnectionError, OSError):
            pass
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def describe(self) -> dict:
        return {"up": asdict(self.up), "down": asdict(self.down)}
