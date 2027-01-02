"""A stand-in for the part of Hugging Face that the online gallery speaks with (F-006), for the tests: one HTTPS server on this machine that answers as
huggingface.co, its storage (cas-server*.xethub.hf.co) and its file servers (us.aws.cdn.hf.co), and as the static host of the page. Chrome is told that these names
are here, so the page, its content policy, the questions before a request (CORS) and the 302 to another host are the real ones.

Written from the source of @huggingface/hub 2.19.1 and from what the real service answered to the HUB; it is NOT the real service. What an upload sends (xorbs and shards)
is taken apart here without that library: lengths and order are checked, the BLAKE3 sums are not."""

import json
import re
import ssl
import struct
import subprocess
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BUCKET, SITE = "banahdang/patchwork-gallery", "3dtwins.netlify.app"
GOOD, READER, OLD, WIDE, OTHER = ("hf_" + k * 34 for k in "GREWX")  # may write; may only read; expired; may do more than it should; sees nothing of this bucket


def lz4_block(b, out, floor):
    i, n = 0, len(b)
    while i < n:
        t = b[i]
        i += 1
        k = t >> 4
        if k == 15:
            while True:
                x = b[i]
                i += 1
                k += x
                if x != 255:
                    break
        out += b[i : i + k]
        i += k
        if i >= n:
            break
        d = b[i] | b[i + 1] << 8
        i += 2
        k = (t & 15) + 4
        if k == 19:
            while True:
                x = b[i]
                i += 1
                k += x
                if x != 255:
                    break
        at = len(out) - d
        assert d and at >= floor
        if d >= k:
            out += out[at : at + k]
        else:
            s = bytes(out[at:])
            out += (s * (k // d + 1))[:k]


def lz4_frame(b):
    assert b[:4] == b"\x04\x22\x4d\x18"
    f, i, out = b[4], 6, bytearray()
    i += 8 * bool(f & 8) + 4 * (f & 1) + 1
    while True:
        (n,) = struct.unpack_from("<I", b, i)
        i += 4
        if not n:
            return bytes(out)
        raw, n = n >> 31, n & 0x7FFFFFFF
        if raw:
            out += b[i : i + n]
        else:
            lz4_block(b[i : i + n], out, len(out) if f & 32 else 0)
        i += n + 4 * bool(f & 16)


def chunks_of(xorb):
    out, i = [], 0
    while i < len(xorb):
        v, a, how, c = xorb[i], int.from_bytes(xorb[i + 1 : i + 4], "little"), xorb[i + 4], int.from_bytes(xorb[i + 5 : i + 8], "little")
        b = xorb[i + 8 : i + 8 + a]
        i += 8 + a
        assert v == 0 and len(b) == a
        if how:
            b = lz4_frame(b)
        if how == 2:  # bytes 0, 4, 8 ... then 1, 5, 9 ...
            o, at = bytearray(len(b)), 0
            for k in range(4):
                m = len(range(k, len(b), 4))
                o[k::4] = b[at : at + m]
                at += m
            b = bytes(o)
        assert len(b) == c
        out.append(b)
    return out


def hash_hex(b):
    return "".join(b[i : i + 8][::-1].hex() for i in range(0, 32, 8))


class FakeHF:
    """files: path -> bytes. log: every request as (host, method, path, authorization, origin). Troubles: see the attributes."""

    def __init__(self, folder: Path, page: int = 1000):
        self.files, self.when, self.log, self.lock, self.xorbs, self.made, self.page = {}, {}, [], threading.Lock(), {}, {}, page
        self.cut = None  # (part of a path, how many times): the line breaks in the middle of such a request
        self.delay, self.refuse, self.private, self.batches, self.site, self.headers, self.on_batch = {}, None, True, [], None, [], None
        self.others = None  # (host, path) -> an answer, for a GPU server at *.trycloudflare.com
        key, crt = folder / "k.pem", folder / "c.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", crt, "-days", "2", "-subj", "/CN=test"], check=True, capture_output=True)
        outer = self

        class H(Handler):
            hf = outer

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        c = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        c.load_cert_chain(crt, key)
        self.server.socket = c.wrap_socket(self.server.socket, server_side=True, do_handshake_on_connect=False)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        names = ("huggingface.co", "*.hf.co", SITE, "evil.example", "*.trycloudflare.com")
        self.flags = ["--no-sandbox", "--disable-background-networking", "--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--no-proxy-server", "--ignore-certificate-errors",
                      "--host-resolver-rules=" + ", ".join(f"MAP {n} 127.0.0.1:{self.port}" for n in names) + ", MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]

    def host(self, folder: Path):
        """The folder of build_static.py with its own headers, at https://3dtwins.netlify.app/"""
        self.site = folder
        self.headers = [tuple(x.strip().split(": ", 1)) for x in (folder / "_headers").read_text().splitlines()[1:] if x.strip()]
        return f"https://{SITE}/"

    def stop(self):
        self.server.shutdown()

    def names(self, part=""):
        return sorted(p for p in self.files if part in p)


class Handler(BaseHTTPRequestHandler):
    protocol_version, hf = "HTTP/1.1", None

    def log_message(self, *a):
        pass

    def say(self, code, body=b"", kind="application/json", more=()):
        b = json.dumps(body).encode() if isinstance(body, (dict, list)) else body
        self.send_response(code)
        for k, v in (("Content-Length", str(len(b))), ("Content-Type", kind), *more):
            self.send_header(k, v)
        o = self.headers.get("Origin")
        if o and self.headers.get("Host") != SITE:
            self.send_header("Access-Control-Allow-Origin", "*" if ".cdn." in self.headers["Host"] else o)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Expose-Headers", "X-Repo-Commit,X-Request-Id,X-Error-Code,X-Error-Message,ETag,Link,Accept-Ranges,Content-Range")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(b)

    def do_OPTIONS(self):
        self.say(204, more=(("Access-Control-Allow-Methods", "GET,HEAD,POST,PUT,DELETE"), ("Access-Control-Allow-Headers", self.headers.get("Access-Control-Request-Headers", "")), ("Access-Control-Max-Age", "5")))

    def do_GET(self):
        self.go()

    def do_POST(self):
        self.go()

    def go(self):
        hf, host = self.hf, self.headers.get("Host", "")
        u = urllib.parse.urlsplit(self.path)
        path, q = urllib.parse.unquote(u.path), urllib.parse.parse_qs(u.query)
        auth = self.headers.get("Authorization", "")
        with hf.lock:
            hf.log.append((host, self.command, self.path, auth, self.headers.get("Origin", "")))
            cut = hf.cut and hf.cut[0] in path and hf.cut[1] > 0 and (self.command == "POST" or host == "us.aws.cdn.hf.co")
            if cut:
                hf.cut = (hf.cut[0], hf.cut[1] - 1)
        n = int(self.headers.get("Content-Length") or 0)
        if cut and self.command == "POST":
            self.rfile.read(n // 2)
            self.close_connection = True
            return self.connection.close()
        body = self.rfile.read(n) if n else b""
        for k, s in hf.delay.items():
            if k in path:
                time.sleep(s)
        try:
            if host == SITE:
                return self.page(path)
            if host.endswith(".trycloudflare.com"):
                a = hf.others and hf.others(host, path)
                return self.say(200, a) if a is not None else self.say(404, {})
            if host == "huggingface.co":
                return self.hub(path, q, auth.removeprefix("Bearer "), body, cut)
            if host.startswith("cas-server") and auth == "Bearer xet-key":
                return self.cas(path, body)
            if host == "us.aws.cdn.hf.co" and path in hf.made:
                b, part = hf.made[path], re.fullmatch(r"bytes=(\d+)-", self.headers.get("Range", ""))
                if part and not cut:
                    k = int(part[1])
                    return self.say(206, b[k:], "application/octet-stream", more=(("Content-Range", f"bytes {k}-{len(b) - 1}/{len(b)}"),))
                if cut:
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(b)))
                    self.send_header("Access-Control-Allow-Origin", self.headers.get("Origin", "*"))
                    self.end_headers()
                    self.wfile.write(b[: len(b) // 2])
                    self.wfile.flush()
                    self.close_connection = True
                    return self.connection.close()
                return self.say(200, b, "application/octet-stream")
            self.say(403, {"error": "no"})
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
            self.close_connection = True

    def page(self, path):
        f = self.hf.site / (path.lstrip("/") or "index.html")
        if "/" in path.lstrip("/") or not f.is_file():
            return self.say(404, b"", "text/plain")
        self.say(200, f.read_bytes(), {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8", ".css": "text/css; charset=utf-8"}.get(f.suffix, "text/plain"), self.hf.headers)

    def hub(self, path, q, token, body, cut):
        hf, api = self.hf, f"/api/buckets/{BUCKET}"
        if path == "/api/whoami-v2" and token in (GOOD, READER, WIDE, OTHER):
            one = {"entity": {"_id": "1", "type": "bucket", "name": BUCKET}, "permissions": ["repo.content.read", "repo.write"]}
            return self.say(200, {"type": "user", "name": "banahdang", "auth": {"accessToken": {"displayName": "x", "role": "write" if token == WIDE else "fineGrained", "fineGrained": {"canReadGatedRepos": False, "global": [], "scoped": [one]}}}})
        if token not in (GOOD, READER, WIDE, OTHER):
            return self.say(401, {"error": "Invalid credentials in Authorization header"})
        if token == OTHER or not (path.startswith(api) or path.startswith(f"/buckets/{BUCKET}/")):
            return self.say(404, {"error": "Repository not found"}, more=(("X-Error-Code", "RepoNotFound"),))
        if hf.refuse and hf.refuse[0] in path:
            return self.say(hf.refuse[1], {"error": "later"})
        if path == api:
            return self.say(200, {"id": BUCKET, "private": hf.private})
        if path == f"{api}/xet-write-token":
            if token == READER:
                return self.say(403, {"error": "You don't have the required permissions"})
            return self.say(200, {"accessToken": "xet-key", "exp": int(time.time()) + 3600, "casUrl": "https://cas-server-direct.xethub.hf.co"})
        if path.startswith(f"{api}/tree"):
            at, deep, skip = path[len(api) + 5 :].strip("/"), q.get("recursive") == ["true"], int(q.get("cursor", ["0"])[0])
            with hf.lock:
                here = sorted((p, len(b)) for p, b in hf.files.items() if not at or p.startswith(at + "/"))
            # seen by the HUB at the real one: a folder that is not there is 200 and [], 1000 entries a page, Link rel="next" that the page may read
            items = [{"type": "file", "path": p, "size": n, "xetHash": "0" * 64, "uploadedAt": hf.when.get(p, "2027-01-02T10:00:00.000Z")} for p, n in here] if deep else []
            items += [{"type": "directory", "path": d, "size": 0} for d in sorted({p.rsplit("/", 1)[0] for p, _ in here})] if deep else []
            more = [("Link", f'<https://huggingface.co{api}/tree/{at}?recursive=true&expand=false&cursor={skip + hf.page}>; rel="next"')] if skip + hf.page < len(items) else []
            return self.say(200, items[skip : skip + hf.page], more=more)
        if path.startswith(f"/buckets/{BUCKET}/resolve/"):
            p = path.split("/resolve/", 1)[1]
            with hf.lock:
                b = hf.files.get(p)
                if b is None:
                    return self.say(404, {"error": "Entry not found"}, more=(("X-Error-Code", "EntryNotFound"),))
                k = f"/signed/{len(hf.made)}/{p.rsplit('/', 1)[1]}"
                hf.made[k] = b
            return self.say(302, b"", more=(("Location", f"https://us.aws.cdn.hf.co{k}?X-Amz-Signature=abc"),))
        if path == f"{api}/batch" and self.command == "POST":
            if token == READER:
                return self.say(403, {"error": "You don't have the required permissions"})
            ops, failed = [json.loads(x) for x in body.decode().split("\n") if x], []
            if hf.on_batch:
                hf.on_batch(ops)
            with hf.lock:
                hf.batches.append(ops)
                for o in ops:
                    if o["type"] == "addFile" and o["xetHash"] in hf.xorbs.get("files", {}):
                        assert o["path"] not in hf.files, "written over"  # the gallery never does that
                        hf.files[o["path"]] = hf.xorbs["files"][o["xetHash"]]
                    elif o["type"] == "deleteFile" and o["path"] in hf.files:
                        del hf.files[o["path"]]
                    else:
                        failed.append({"path": o["path"], "error": "not found"})
            return self.say(422 if failed else 200, {"success": not failed, "processed": len(ops), "succeeded": len(ops) - len(failed), "failed": failed})
        self.say(404, {"error": "unknown"})

    def cas(self, path, body):
        hf = self.hf
        if m := re.fullmatch(r"/v1/xorbs/default/([0-9a-f]{64})", path):
            hf.xorbs[m[1]] = chunks_of(body)
            return self.say(200, {"was_inserted": True})
        if path == "/v1/shards":
            i, files = 48, hf.xorbs.setdefault("files", {})
            while body[i : i + 32] != b"\xff" * 32:
                name = hash_hex(body[i : i + 32])
                flags, n = struct.unpack_from("<II", body, i + 32)
                i += 48
                out = []
                for _ in range(n):
                    x = hash_hex(body[i : i + 32])
                    _, size, a, b = struct.unpack_from("<IIII", body, i + 32)
                    part = b"".join(hf.xorbs[x][a:b])
                    assert len(part) == size
                    out.append(part)
                    i += 48
                i += 48 * n * bool(flags & 0x80000000) + 48 * bool(flags & 0x40000000)
                files[name] = b"".join(out)
            return self.say(200, {"result": 1})
        self.say(404, {"error": "unknown chunk"})
