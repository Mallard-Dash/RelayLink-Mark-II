#!/usr/bin/env python3
"""Temporary read-only relay so the ESP32 can reach Prometheus through this computer.

The ESP32 asks http://<this computer>:8590 and this forwards instant queries to the real
Prometheus, which this computer can reach (e.g. over Tailscale). Only GET /api/v1/query
is forwarded, and it listens on one interface address only, never on all of them.

  python3 tools/prom_relay.py --listen 192.168.0.10 --upstream http://192.168.1.10:8590
Stop it with Ctrl+C. Anyone on that network can read these metrics while it runs.
"""
import argparse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

args = argparse.ArgumentParser()
args.add_argument("--listen", required=True, help="this computer's LAN IP address")
args.add_argument("--port", type=int, default=8590)
args.add_argument("--upstream", required=True, help="real Prometheus, e.g. http://192.168.1.10:8590")
opts = args.parse_args()


class Relay(BaseHTTPRequestHandler):
    def do_GET(self):
        parts = urlsplit(self.path)
        if parts.path != "/api/v1/query":
            self.send_error(404)
            return
        try:
            with urllib.request.urlopen(opts.upstream + parts.path + "?" + parts.query, timeout=6) as r:
                body, status = r.read(), r.status
        except Exception as e:  # upstream down or unreachable
            self.send_error(502, str(e)[:80])
            return
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *a):
        print("relay:", fmt % a, flush=True)


print("relay: %s:%d -> %s" % (opts.listen, opts.port, opts.upstream), flush=True)
ThreadingHTTPServer((opts.listen, opts.port), Relay).serve_forever()
