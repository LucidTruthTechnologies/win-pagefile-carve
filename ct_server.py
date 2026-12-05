"""Kit file server and guest report collector for the chosen-text pagefile study.

    python3 ct_server.py --kit DIR --log-dir DIR [--bind 192.168.122.1] [--port 6969]

    GET  /kit/<file>   a file directly inside --kit (no subfolders); .html, .jpg, .png and .css are
                       sent with their own content type, anything else as application/octet-stream
    GET  /status       {"collected": N}
    POST /collect      one JSON report from the guest, appended to <log-dir>/collect.jsonl

The guest script ct.ps1 fetches its kit from /kit/ and posts every report to /collect.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = "0.2.0"
MAX_REPORT = 64 << 20
CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".jpg": "image/jpeg", ".png": "image/png", ".css": "text/css"}


def make_server(kit: Path, log_dir: Path, bind: str, port: int) -> ThreadingHTTPServer:
    collect = log_dir / "collect.jsonl"
    lock = threading.Lock()
    count = [0]

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            with lock, open(log_dir / "http.log", "a") as f:
                f.write(f"{datetime.now(timezone.utc).isoformat()} {self.client_address[0]} {format % args}\n")

        def _send(self, code: int, body: bytes, ctype: str = "text/plain") -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/status":
                self._send(200, json.dumps({"collected": count[0]}).encode(), "application/json")
                return
            m = re.fullmatch(r"/kit/([A-Za-z0-9][A-Za-z0-9._-]{0,80})", path)
            if not m or not (kit / m.group(1)).is_file():
                self._send(404, b"not found\n")
                return
            f = kit / m.group(1)
            self.send_response(200)
            # a browser has to be told what a page and its pictures are, or it downloads them
            self.send_header("Content-Type", CONTENT_TYPES.get(f.suffix.lower(), "application/octet-stream"))
            self.send_header("Content-Length", str(f.stat().st_size))
            self.end_headers()
            if self.command != "HEAD":
                with open(f, "rb") as src:
                    while chunk := src.read(1 << 20):
                        self.wfile.write(chunk)

        do_HEAD = do_GET

        def do_POST(self) -> None:
            if self.path.split("?", 1)[0] != "/collect":
                self._send(404, b"not found\n")
                return
            n = int(self.headers.get("Content-Length", "0") or 0)
            if n <= 0 or n > MAX_REPORT:
                self._send(413, b"bad length\n")
                return
            raw = self.rfile.read(n)
            try:
                rec = json.loads(raw.decode("utf-8-sig"))
                if not isinstance(rec, dict):
                    raise ValueError("not an object")
            except (ValueError, UnicodeDecodeError) as e:
                rec = {"step": "unparsed", "error": str(e), "raw": raw[:2000].decode("latin-1")}
            rec["host_utc"] = datetime.now(timezone.utc).isoformat()
            with lock, open(collect, "a") as f:
                f.write(json.dumps(rec) + "\n")
                count[0] += 1
            self._send(200, b"ok\n")

    return ThreadingHTTPServer((bind, port), Handler)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="ct_server.py", description=(__doc__ or "").split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    p.add_argument("-v", "--version", action="version", version=VERSION)
    p.add_argument("--kit", required=True, type=Path)
    p.add_argument("--log-dir", required=True, type=Path)
    p.add_argument("--bind", default="192.168.122.1")
    p.add_argument("--port", type=int, default=6969)
    a = p.parse_args(argv)
    if not a.kit.is_dir():
        print(f"ct_server: kit folder not found: {a.kit}", file=sys.stderr)
        return 4
    a.log_dir.mkdir(parents=True, exist_ok=True)
    try:
        srv = make_server(a.kit, a.log_dir, a.bind, a.port)
    except OSError as e:
        print(f"ct_server: cannot listen on {a.bind}:{a.port}: {e}", file=sys.stderr)
        return 1
    print(f"ct_server {VERSION} on http://{a.bind}:{a.port} kit {a.kit} log {a.log_dir}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
