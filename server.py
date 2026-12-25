#!/usr/bin/env python3
"""Live mode: serve the terminal at http://localhost:8000 and keep its data fresh.

  python3 server.py
  PORT=9000 REFRESH_SECONDS=15 python3 server.py

While the US market is open, quotes refresh every REFRESH_SECONDS (default 20).
Outside market hours the refresh slows to every 5 minutes.
"""
import functools
import http.server
import os
import threading
import time

import build

PORT = int(os.environ.get("PORT", "8000"))
LIVE = max(10, int(os.environ.get("REFRESH_SECONDS", "20")))
IDLE = 300
SITE = os.path.join(build.ROOT, "site")


def refresher():
    while True:
        is_open = False
        try:
            snap = build.run(log=lambda *a: None)
            reg = snap["session"].get("regular")
            is_open = bool(reg and reg["start"] <= time.time() < reg["end"])
            print(time.strftime("%H:%M:%S"), "data refreshed ·", "market open" if is_open else "market closed", flush=True)
        except Exception as e:
            print(time.strftime("%H:%M:%S"), "refresh failed:", e, flush=True)
        time.sleep(LIVE if is_open else IDLE)


class Handler(http.server.SimpleHTTPRequestHandler):
    def end_headers(self):
        if self.path.startswith("/data/"):
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    threading.Thread(target=refresher, daemon=True).start()
    srv = http.server.ThreadingHTTPServer(("0.0.0.0", PORT), functools.partial(Handler, directory=SITE))
    print(f"US market terminal → http://localhost:{PORT}  (Ctrl+C to stop)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
