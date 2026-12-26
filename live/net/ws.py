"""Minimal WebSocket (RFC 6455) over asyncio streams: standard library + numpy (unmasking) only.

Covers what this module needs: the server and client handshake, text / binary messages, fragmentation, ping / pong,
close, a message size limit. No extensions (no permessage-deflate: the payload is JPEG and quantised points).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import struct
from typing import Optional

import numpy as np

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
TEXT, BINARY, CLOSE, PING, PONG = 1, 2, 8, 9, 10


class WsClosed(ConnectionError):
    def __init__(self, code: int = 1006, reason: str = ""):
        super().__init__(f"websocket closed ({code}) {reason}".strip())
        self.code, self.reason = code, reason


def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


def mask_bytes(data: bytes, key: bytes) -> bytes:
    n = len(data)
    if n == 0:
        return b""
    a = np.frombuffer(data, np.uint8)
    k = np.resize(np.frombuffer(key, np.uint8), n)
    return (a ^ k).tobytes()


class WebSocket:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, client: bool, max_size: int = 8 * 2 ** 20):
        self.r, self.w, self.client, self.max_size = reader, writer, client, max_size
        self._lock = asyncio.Lock()
        self.closed = False
        self.bytes_in = self.bytes_out = 0

    async def _read_frame(self) -> tuple:
        try:
            b0, b1 = await self.r.readexactly(2)
            n = b1 & 0x7F
            if n == 126:
                n, = struct.unpack(">H", await self.r.readexactly(2))
            elif n == 127:
                n, = struct.unpack(">Q", await self.r.readexactly(8))
            fin, op, masked = bool(b0 & 0x80), b0 & 0x0F, bool(b1 & 0x80)
            if b0 & 0x70:
                await self._fail(1002, "reserved bits")
            if masked == self.client:  # a client must mask, a server must not
                await self._fail(1002, "masking")
            if op >= 8 and (n > 125 or not fin):
                await self._fail(1002, "control frame")
            if n > self.max_size:
                await self._fail(1009, "message too large")
            key = await self.r.readexactly(4) if masked else None
            data = await self.r.readexactly(n)
        except (asyncio.IncompleteReadError, ConnectionError, OSError) as exc:
            if isinstance(exc, WsClosed):
                raise
            self.closed = True
            raise WsClosed(1006, type(exc).__name__) from None
        self.bytes_in += n
        return fin, op, mask_bytes(data, key) if key else data

    async def _fail(self, code: int, why: str) -> None:
        await self.close(code, why)
        raise WsClosed(code, why)

    max_fragments = 1024  # per message: empty fragments would pass the size limit for ever (QA L-006 M1)

    async def recv(self):
        """Next message: ``str`` (text) or ``bytes`` (binary). Raises :class:`WsClosed`."""
        parts: list = []
        size, kind = 0, None
        while True:
            fin, op, data = await self._read_frame()
            if op == PING:
                await self._send_frame(PONG, data)
                continue
            if op == PONG:
                continue
            if op == CLOSE:
                code = struct.unpack(">H", data[:2])[0] if len(data) >= 2 else 1005
                await self.close(1000 if code == 1005 else code)
                raise WsClosed(code, data[2:].decode("utf-8", "replace"))
            if op in (TEXT, BINARY):
                if kind is not None:
                    await self._fail(1002, "interleaved message")
                kind = op
            elif op != 0 or kind is None:
                await self._fail(1002, "unexpected opcode")
            parts.append(data)
            if len(parts) > self.max_fragments:
                await self._fail(1009, "too many fragments")
            size += len(data)
            if size > self.max_size:
                await self._fail(1009, "message too large")
            if fin:
                full = b"".join(parts)
                if kind == BINARY:
                    return full
                try:
                    return full.decode("utf-8")
                except UnicodeDecodeError:
                    await self._fail(1007, "bad utf-8")

    async def _send_frame(self, op: int, data: bytes) -> None:
        if self.closed:
            raise WsClosed(1006, "already closed")
        n = len(data)
        m = 0x80 if self.client else 0
        if n < 126:
            head = struct.pack(">BB", 0x80 | op, m | n)
        elif n < 65536:
            head = struct.pack(">BBH", 0x80 | op, m | 126, n)
        else:
            head = struct.pack(">BBQ", 0x80 | op, m | 127, n)
        if self.client:
            key = os.urandom(4)
            head += key
            data = mask_bytes(data, key)
        async with self._lock:
            try:
                self.w.write(head + data)
                await self.w.drain()
            except (ConnectionError, OSError, RuntimeError, AttributeError) as exc:  # AttributeError: asyncio's TLS transport after the other side has closed
                self.closed = True
                raise WsClosed(1006, type(exc).__name__) from None
        self.bytes_out += n

    async def send(self, msg) -> None:
        if isinstance(msg, str):
            await self._send_frame(TEXT, msg.encode("utf-8"))
        else:
            await self._send_frame(BINARY, bytes(msg))

    async def ping(self) -> None:
        await self._send_frame(PING, b"")

    async def close(self, code: int = 1000, reason: str = "") -> None:
        if not self.closed:
            try:
                await asyncio.wait_for(self._send_frame(CLOSE, struct.pack(">H", code) + reason.encode()[:100]), 2.0)
            except (WsClosed, asyncio.TimeoutError):
                pass
        self.closed = True
        try:
            self.w.close()
        except (ConnectionError, OSError, RuntimeError):
            pass

    def abort(self) -> None:
        """Cut the TCP connection without a close frame (tests: a phone that loses the network)."""
        self.closed = True
        if self.w.transport:
            self.w.transport.abort()


USER_AGENT = "patchwork-live-net/0.1"  # proxies refuse requests that name no client


async def connect(host: str, port: int, path: str = "/ws", ssl=None, max_size: int = 64 * 2 ** 20, addr: Optional[str] = None) -> WebSocket:
    """``addr``: connect to this IP address, but ask for ``host`` (TLS name and Host header)."""
    reader, writer = await asyncio.open_connection(addr or host, port, ssl=ssl, **({"server_hostname": host} if ssl and addr else {}))
    at = host if port == (443 if ssl else 80) else f"{host}:{port}"
    key = base64.b64encode(os.urandom(16)).decode()
    writer.write((f"GET {path} HTTP/1.1\r\nHost: {at}\r\nUser-Agent: {USER_AGENT}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                  f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
    try:
        await writer.drain()
        head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
    except (asyncio.IncompleteReadError, ConnectionError) as exc:
        writer.close()
        raise WsClosed(1006, type(exc).__name__) from None
    lines = head.split("\r\n")
    hdr = parse_headers(lines[1:])
    if " 101 " not in lines[0] + " " or hdr.get("sec-websocket-accept") != accept_key(key):
        writer.close()
        raise WsClosed(1002, f"handshake refused: {lines[0]}")
    return WebSocket(reader, writer, client=True, max_size=max_size)


def parse_headers(lines) -> dict:
    out: dict = {}
    for ln in lines:
        k, sep, v = ln.partition(":")
        if sep:
            out[k.strip().lower()] = v.strip()
    return out


def upgrade_response(headers: dict) -> Optional[bytes]:
    """101 response bytes for a valid upgrade request, else None."""
    key = headers.get("sec-websocket-key")
    if "websocket" not in headers.get("upgrade", "").lower() or not key or headers.get("sec-websocket-version") != "13":
        return None
    return (f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {accept_key(key)}\r\n\r\n").encode()
