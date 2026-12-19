"""The break-glass script against a local stand-in for Cloudflare's API: the request it really sends, the rules
it refuses on, and that a dead control plane never stops it. Real Cloudflare has not seen this request yet."""
import json
import os
import pathlib
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

SCRIPT = pathlib.Path(__file__).with_name("cf_break_glass.py")


class Fake(BaseHTTPRequestHandler):
    calls: list = []
    refuse = False

    def log_message(self, *_):
        pass

    def _answer(self, body, code=200):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        Fake.calls.append(("GET", self.path, None, self.headers.get("Authorization")))
        self._answer({"success": True, "result": {"random_steering": {"pool_weights": {"p-aws": 0.7, "p-gcp": 0.3}}}})

    def do_PATCH(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Fake.calls.append(("PATCH", self.path, body, self.headers.get("Authorization")))
        self._answer({"success": not Fake.refuse, "errors": ["no"] if Fake.refuse else [], "result": {}})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Fake.calls.append(("POST", self.path, body, self.headers.get("Authorization")))
        Fake.access = (self.headers.get("CF-Access-Client-Id"), self.headers.get("CF-Access-Client-Secret"))
        self._answer({"id": "x"}, 201)


class BreakGlass(unittest.TestCase):
    def setUp(self):
        Fake.calls, Fake.refuse = [], False
        self.server = HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def run_script(self, weights="aws=0,gcp=100", **env):
        full = {**os.environ, "CF_API_TOKEN": "cf-token", "CF_ZONE_ID": "zone", "CF_LB_ID": "lb", "CF_API_BASE": self.base,
                "CF_POOL_IDS": json.dumps({"aws": "p-aws", "gcp": "p-gcp"}), "CB_CP_API": self.base, "CB_CP_TOKEN": "cp-token", **env}
        return subprocess.run([sys.executable, "-I", str(SCRIPT), "--weights", weights, "--reason", "test"],
                              capture_output=True, text=True, env=full, timeout=30)

    def test_it_patches_pool_weights_and_records_the_change(self):
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        patch = next(c for c in Fake.calls if c[0] == "PATCH")
        self.assertEqual(patch[1], "/zones/zone/load_balancers/lb")
        self.assertEqual(patch[2], {"random_steering": {"default_weight": 0, "pool_weights": {"p-aws": 0.0, "p-gcp": 1.0}}})
        self.assertEqual(patch[3], "Bearer cf-token")
        post = next(c for c in Fake.calls if c[0] == "POST")
        self.assertEqual((post[1], post[2]["source"], post[2]["weights"], post[3]), ("/traffic-changes", "break_glass", {"aws": 0, "gcp": 100}, "Bearer cp-token"))
        self.assertIn("terraform.tfvars.json", done.stderr)

    def test_the_record_carries_the_access_token_through_the_edge(self):
        done = self.run_script(CB_CP_ACCESS_ID="cp-id", CB_CP_ACCESS_SECRET="cp-secret")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(Fake.access, ("cp-id", "cp-secret"))

    def test_weights_terraform_would_reject_never_reach_cloudflare(self):
        for bad in ("aws=95,gcp=5", "aws=60,gcp=60", "aws=100", "aws=50,gcp=40,azure=10", "nonsense"):
            done = self.run_script(bad)
            self.assertNotEqual(done.returncode, 0, bad)
        self.assertEqual(Fake.calls, [])

    def test_a_refusal_fails_and_records_nothing(self):
        Fake.refuse = True
        done = self.run_script()
        self.assertNotEqual(done.returncode, 0)
        self.assertFalse([c for c in Fake.calls if c[0] == "POST"])

    def test_a_dead_control_plane_warns_and_still_succeeds(self):
        done = self.run_script(CB_CP_API="http://127.0.0.1:9")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("not recorded", done.stderr)
        self.assertTrue([c for c in Fake.calls if c[0] == "PATCH"])

    def test_no_control_plane_configured_warns_and_still_succeeds(self):
        done = self.run_script(CB_CP_TOKEN="")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("not recorded", done.stderr)


if __name__ == "__main__":
    unittest.main()
