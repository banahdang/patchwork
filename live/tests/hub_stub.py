"""A made-up Hugging Face Hub for tests (S-001): one Space, and what was asked of it. Not a copy of the real one: only the paths and fields the switch uses."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakeHub:
    def __init__(self, space="me/gpu", token="hub-token-of-the-test", stage="PAUSED", hardware="l40sx1", sleep_s=600, port=0):
        self.space, self.token, self.stage, self.hardware, self.sleep_s = space, token, stage, hardware, sleep_s
        self.calls, self.fail, self.after_restart = [], {}, "RUNNING_BUILDING"
        hub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _do(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                what = self.path.rpartition("/")[2]
                hub.calls.append((self.command, what))
                code = hub.fail.get(what)
                if self.path != f"/api/spaces/{hub.space}/{what}" or (self.command == "GET") != (what == "runtime"):
                    code = 404
                elif self.headers.get("Authorization") != f"Bearer {hub.token}":
                    code = 401
                if code is None:
                    if what == "restart":
                        hub.stage = hub.after_restart
                    elif what == "pause":
                        hub.stage = "PAUSED"
                    elif what == "sleeptime":
                        hub.sleep_s = body["seconds"]
                    code, out = 200, {"stage": hub.stage, "hardware": {"current": None if hub.stage == "PAUSED" else hub.hardware, "requested": hub.hardware}, "gcTimeout": hub.sleep_s}
                else:
                    out = {"error": "secret detail " + str(self.headers.get("Authorization"))}
                data = json.dumps(out).encode()
                self.send_response(code)
                if code in (301, 307):
                    self.send_header("Location", "http://127.0.0.1:9/elsewhere")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = _do

        self.http = ThreadingHTTPServer(("127.0.0.1", port), H)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}"

    def asked(self, what):
        return sum(c[1] == what for c in self.calls)

    def stop(self):
        self.http.shutdown()
        self.http.server_close()
