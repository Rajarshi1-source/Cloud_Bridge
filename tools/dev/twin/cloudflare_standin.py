#!/usr/bin/env python3
"""Stands in for Cloudflare's load balancer API on the twin, so tools/cf_break_glass.py really moves the edge's
traffic. It accepts only what the real script sends and proves the path, not Cloudflare's own API."""
import json
import os
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

POOLS = {"pool-aws": "aws", "pool-gcp": "gcp"}
TOKEN = os.environ["CF_API_TOKEN"]
state = {"random_steering": {"default_weight": 0, "pool_weights": {}}}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print(f"{self.address_string()} {fmt % args}", flush=True)

    def answer(self, code, body):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def allowed(self):
        if self.headers.get("Authorization") != f"Bearer {TOKEN}" or self.path != "/zones/twin-zone/load_balancers/twin-lb":
            self.answer(403, {"success": False, "errors": [{"message": "forbidden"}]})
            return False
        return True

    def do_GET(self):
        if self.allowed():
            self.answer(200, {"success": True, "result": state})

    def do_PATCH(self):
        if not self.allowed():
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        pool_weights = body["random_steering"]["pool_weights"]
        shares = ",".join(f"{POOLS[pool]}={round(share * 100)}" for pool, share in pool_weights.items())
        done = subprocess.run(["python3", "-I", "/repo/tools/dev/twin/edge_config.py", "/repo", "/twin-edge/lb.yaml", "--weights", shares],
                              capture_output=True, text=True)
        if done.returncode:
            self.answer(400, {"success": False, "errors": [{"message": done.stderr}]})
            return
        state["random_steering"] = body["random_steering"]
        self.answer(200, {"success": True, "result": state})


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
