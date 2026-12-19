"""The two inputs of a unit cost that aren't on the bill: how many requests, and each service's share."""
from __future__ import annotations

import json
import math
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

SERVICES = ("api-gateway", "order-service", "inventory-service")
# As cb:requests:rate5m counts them: the monitor's probes and scrapes aren't work done for a user.
SELECTOR = 'uri!~"/actuator.*|/healthz.*|/admin.*"'


def _get_json(url: str, params: dict, headers: dict | None = None) -> dict:
    request = urllib.request.Request(f"{url}?{urllib.parse.urlencode(params)}", headers=headers or {})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def _number(text: str) -> float | None:
    value = float(text)
    return None if math.isnan(value) or math.isinf(value) else value


def request_volumes(prom_url: str, day: date, known_cells: set[str], query=_get_json) -> list[tuple]:
    """One UTC day's totals per cell and service, with increase() at the day's end. Never averaged rates."""
    at = datetime(day.year, day.month, day.day, tzinfo=timezone.utc) + timedelta(days=1)

    def run(expr: str) -> dict:
        answer = query(f"{prom_url}/api/v1/query", {"query": expr, "time": at.isoformat()})
        return {(s["metric"]["cb_cell"], s["metric"]["service"]): _number(s["value"][1]) for s in answer["data"]["result"]}

    totals = run(f"sum by (cb_cell, service) (increase(http_server_requests_seconds_count{{{SELECTOR}}}[1d]))")
    errors = run(f'sum by (cb_cell, service) (increase(http_server_requests_seconds_count{{{SELECTOR},status=~"5.."}}[1d]))')
    p95 = run(f"histogram_quantile(0.95, sum by (cb_cell, service, le) (increase(http_server_requests_seconds_bucket{{{SELECTOR}}}[1d]))) * 1000")
    return [(day, cell, service, int(count), int(errors.get((cell, service)) or 0), p95.get((cell, service)))
            for (cell, service), count in totals.items()
            if count is not None and cell in known_cells and service in SERVICES]


def allocation_shares(prom_url: str, day: date, known_cells: set[str], query=_get_json) -> list[tuple]:
    """Each service's share of its whole cell's CPU and memory that day, from what OpenCost in the cell exports
    and the agent pushes out. Nothing reaches into a cell for it, as OpenCost's own API would need."""
    at = datetime(day.year, day.month, day.day, tzinfo=timezone.utc) + timedelta(days=1)
    pod_is_service = f'"service", "$1", "pod", "({"|".join(SERVICES)})-.*"'

    def run(expr: str) -> list[dict]:
        return query(f"{prom_url}/api/v1/query", {"query": expr, "time": at.isoformat()})["data"]["result"]

    def shares(metric: str) -> dict:
        totals = {s["metric"]["cb_cell"]: _number(s["value"][1]) for s in run(f"sum by (cb_cell) (sum_over_time({metric}[1d]))")}
        used = run(f'sum by (cb_cell, service) (label_replace(sum_over_time({metric}{{namespace="cb-app"}}[1d]), {pod_is_service}))')
        return {(s["metric"]["cb_cell"], s["metric"]["service"]): _number(s["value"][1]) / totals[s["metric"]["cb_cell"]]
                for s in used if s["metric"].get("service") and totals.get(s["metric"]["cb_cell"]) and _number(s["value"][1]) is not None}

    cpu, memory = shares("container_cpu_allocation"), shares("container_memory_allocation_bytes")
    # No share is better than a made-up one: without both, the ledger shows that cost as unallocated.
    return [(day, cell, service, share, memory[(cell, service)], None)
            for (cell, service), share in cpu.items() if cell in known_cells and (cell, service) in memory]
