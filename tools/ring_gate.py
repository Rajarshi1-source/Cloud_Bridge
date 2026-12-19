#!/usr/bin/env python3
"""May the canary ring's digests go on to the main ring? ring-promote.yml asks after its soak.

    CB_PROM_URL=https://prom.<domain> CF_ACCESS_CLIENT_ID=... CF_ACCESS_CLIENT_SECRET=... \\
    python3 tools/ring_gate.py --canary cb-gcp-budget --main cb-aws-budget

Passes only on measured numbers: burn rate under 1 over the soak, and p95 within 10% of the main ring. A query
that has no answer fails the gate. A promotion is only ever held back by that, and silence isn't health.
"""
import argparse
import json
import math
import os
import sys
import urllib.parse
import urllib.request

SLO_ERROR_BUDGET = 0.005  # 99.5% availability


def query(prom_url: str, expr: str, headers: dict[str, str]) -> float | None:
    url = f"{prom_url}/api/v1/query?{urllib.parse.urlencode({'query': expr})}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=20) as response:
        result = json.load(response)["data"]["result"]
    if not result:
        return None
    value = float(result[0]["value"][1])
    return None if math.isnan(value) or math.isinf(value) else value


def decide(burn: float | None, canary_p95: float | None, main_p95: float | None, max_burn: float, max_ratio: float) -> tuple[bool, str]:
    if burn is None:
        return False, "no burn rate: the canary has served no measured requests"
    if canary_p95 is None or main_p95 is None:
        return False, f"no p95 to compare (canary {canary_p95}, main {main_p95})"
    if burn >= max_burn:
        return False, f"burn rate {burn:.2f} is not under {max_burn}"
    # Under a millisecond, the ratio of two rounding errors says nothing: main's p95 is really no measurement.
    if main_p95 <= 0.001:
        return False, f"main ring p95 {main_p95 * 1000:.3f} ms is too small to compare against"
    ratio = canary_p95 / main_p95
    if ratio >= max_ratio:
        return False, f"canary p95 is {ratio:.2f}x the main ring's, limit {max_ratio}x"
    return True, f"burn {burn:.2f}, canary p95 {canary_p95 * 1000:.0f} ms, main {main_p95 * 1000:.0f} ms ({ratio:.2f}x)"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--canary", required=True)
    parser.add_argument("--main", required=True)
    parser.add_argument("--window", default="30m", help="the soak")
    parser.add_argument("--max-burn", type=float, default=1.0)
    parser.add_argument("--max-p95-ratio", type=float, default=1.10)
    args = parser.parse_args()
    env = os.environ
    headers = {}
    if env.get("CF_ACCESS_CLIENT_ID"):
        headers = {"CF-Access-Client-Id": env["CF_ACCESS_CLIENT_ID"], "CF-Access-Client-Secret": env["CF_ACCESS_CLIENT_SECRET"]}
    users = 'service="api-gateway",uri!~"/actuator.*|/healthz.*|/admin.*"'

    def errors(cell: str) -> str:
        selector = f'{users},cb_cell="{cell}"'
        return (f'(sum(rate(http_server_requests_seconds_count{{{selector},status=~"5.."}}[{args.window}])) '
                f'or 0 * sum(rate(http_server_requests_seconds_count{{{selector}}}[{args.window}]))) '
                f'/ sum(rate(http_server_requests_seconds_count{{{selector}}}[{args.window}])) / {SLO_ERROR_BUDGET}')

    def p95(cell: str) -> str:
        return (f'histogram_quantile(0.95, sum by (le) (rate(http_server_requests_seconds_bucket{{{users},cb_cell="{cell}"}}[{args.window}])))')

    passed, why = decide(query(env["CB_PROM_URL"], errors(args.canary), headers), query(env["CB_PROM_URL"], p95(args.canary), headers),
                         query(env["CB_PROM_URL"], p95(args.main), headers), args.max_burn, args.max_p95_ratio)
    print(("PASS: " if passed else "HOLD: ") + why)
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
