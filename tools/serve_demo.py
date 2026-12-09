#!/usr/bin/env python3
"""Serve the RedNote Lens demo page (and the repo) for local previewing.

The demo lives at ``extension/demo/`` and loads the extension's real scripts via
relative paths, so the server has to expose the repository root. Requests to
``/`` are redirected to the demo so a browser preview lands on something useful.

    python tools/serve_demo.py                 # http://127.0.0.1:8000
    python tools/serve_demo.py --host 0.0.0.0  # reachable from a VM/container
"""

from __future__ import annotations

import argparse
import functools
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DEMO_PATH = "/extension/demo/"
ROOT = Path(__file__).resolve().parents[1]


class DemoHandler(SimpleHTTPRequestHandler):
    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".js": "text/javascript; charset=utf-8",
        ".mjs": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".json": "application/json",
        ".mp4": "video/mp4",
        ".svg": "image/svg+xml",
        ".md": "text/markdown; charset=utf-8",
    }

    def do_GET(self) -> None:  # noqa: N802 - stdlib naming
        if self.path in ("/", "/index.html"):
            self.send_response(302)
            self.send_header("Location", DEMO_PATH)
            self.end_headers()
            return
        super().do_GET()

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, fmt: str, *args) -> None:  # keep the console readable
        if " 404 " in (fmt % args) or " 500 " in (fmt % args):
            super().log_message(fmt, *args)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    handler = functools.partial(DemoHandler, directory=str(ROOT))
    server = ThreadingHTTPServer((args.host, args.port), handler)
    print(f"RedNote Lens demo: http://{args.host}:{args.port}{DEMO_PATH}")
    print(f"Repository root served from {ROOT} (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping…")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
