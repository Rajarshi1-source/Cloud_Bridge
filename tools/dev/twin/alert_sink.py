#!/usr/bin/env python3
"""Stands in for Slack, the Event-Driven Ansible webhook and GitHub's dispatches API on the twin: records what
Alertmanager, Argo CD and ansible-rulebook sent, one JSON line per delivery, so `twin.sh burn`, `notify` and `eda` can
prove it arrived. While `twin.sh eda` runs the real rulebook, what came for it is passed on."""
import json
import os
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

OUT = Path(os.environ.get("ALERT_SINK_FILE", "/alerts/received.jsonl"))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print(f"{self.address_string()} {fmt % args}", flush=True)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        record = {"path": self.path, "body": body.decode("utf-8", "replace"), "authorization": self.headers.get("Authorization")}
        with OUT.open("a", encoding="utf-8") as out:
            out.write(json.dumps(record) + "\n")
        if self.path == "/endpoint":
            try:
                urllib.request.urlopen(urllib.request.Request("http://eda-rulebook:5000/endpoint", data=body, headers={"Content-Type": "application/json"}), timeout=5)
            except OSError:
                pass              # not running, which is the usual case
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")   # Alertmanager's Slack notifier retries on anything else, as Slack answers "ok"


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 5000), Handler).serve_forever()
