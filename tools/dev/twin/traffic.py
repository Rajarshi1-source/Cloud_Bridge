#!/usr/bin/env python3
"""Steady user traffic through the twin's edge during a drill, and what those users saw: Prometheus only knows
about the requests that reached a cell. Each request carries no cookie, so it follows the current weights.

    traffic.py <host> <port> <rate per second> <seconds> <summary.json>
Ends early, and still writes its summary, when <summary.json>.stop appears.
"""
import collections
import json
import pathlib
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid

host, port, rate, duration, out = sys.argv[1], sys.argv[2], float(sys.argv[3]), int(sys.argv[4]), pathlib.Path(sys.argv[5])
stop_file = out.with_suffix(".json.stop")
stop_file.unlink(missing_ok=True)
CONTEXT = ssl.create_default_context(cafile=sys.argv[6] if len(sys.argv) > 6 else None)
ORDER_EVERY = 20   # one request in 20 is an order: a write has to survive the move too
TIMEOUT = 5
lock = threading.Lock()
samples = []


def request(number: int) -> None:
    client = f"198.18.{number % 200}.{number % 250 + 1}"   # the gateway rate-limits per CF-Connecting-IP
    headers = {"CF-Connecting-IP": client}
    order = number % ORDER_EVERY == 0
    if order:
        body = json.dumps({"customerId": str(uuid.uuid4()),
                           "items": [{"sku": "SKU-1", "qty": 1, "pricePaise": 49900}]}).encode()
        headers |= {"Idempotency-Key": str(uuid.uuid4()), "Content-Type": "application/json"}
        target = urllib.request.Request(f"https://{host}:{port}/orders", data=body, headers=headers)
    else:
        target = urllib.request.Request(f"https://{host}:{port}/inventory/SKU-1", headers=headers)
    began, cell = time.time(), None
    try:
        with urllib.request.urlopen(target, timeout=TIMEOUT, context=CONTEXT) as response:
            response.read()
            status, cell = response.status, response.headers.get("X-CB-Cell")
    except urllib.error.HTTPError as answered:
        status, cell = answered.code, answered.headers.get("X-CB-Cell")
    except OSError:
        status = 0  # no answer at all, the worst a user can see
    with lock:
        samples.append({"t": began, "ms": (time.time() - began) * 1000, "kind": "order" if order else "read", "status": status, "cell": cell})


threads, number, started = [], 0, time.time()
while time.time() - started < duration and not stop_file.exists():
    thread = threading.Thread(target=request, args=(number,), daemon=True)
    thread.start()
    threads.append(thread)
    number += 1
    time.sleep(max(0.0, started + number / rate - time.time()))
for thread in threads:
    thread.join(TIMEOUT + 2)

with lock:
    done = list(samples)
statuses = collections.Counter(f"{s['kind']} {s['status']}" for s in done)
cells = collections.Counter(s["cell"] or "none" for s in done)
failed = [s for s in done if s["status"] == 0 or s["status"] >= 500]
latencies = sorted(s["ms"] for s in done if s["status"] and s["status"] < 500)
# Per 30 s: which cell answered. Shows the move itself, independently of what the playbook believes it did.
buckets = collections.defaultdict(collections.Counter)
for s in done:
    buckets[int((s["t"] - started) // 30) * 30][s["cell"] or "none"] += 1
out.write_text(json.dumps({
    "started": started, "seconds": round(time.time() - started), "requests": len(done),
    "statuses": dict(sorted(statuses.items())), "cells": dict(cells),
    "failed": len(failed), "no_answer": sum(1 for s in done if s["status"] == 0),
    "failed_at": [s["t"] for s in failed],  # all of them: not_served below is cut short for the report's table
    "not_served": [{"at": s["t"], "kind": s["kind"], "status": s["status"], "cell": s["cell"]}
                   for s in done if s["status"] == 0 or s["status"] >= 500 or (s["kind"] == "order" and s["status"] != 201)][:200],
    "p95_ms": round(latencies[int(len(latencies) * 0.95)]) if latencies else None,
    "max_ms": round(latencies[-1]) if latencies else None,
    "timeline": {str(k): dict(v) for k, v in sorted(buckets.items())},
}, indent=1) + "\n")
