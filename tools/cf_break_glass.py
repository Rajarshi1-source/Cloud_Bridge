#!/usr/bin/env python3
"""Change pool weights through the Cloudflare API when the traffic stack can't be applied: the one sanctioned
way around Terraform, for an incident where its state backend or CI is down.

    CF_API_TOKEN=... CF_ZONE_ID=... CF_LB_ID=... CF_POOL_IDS='{"aws": "...", "gcp": "..."}' \\
    CB_CP_API=... CB_CP_TOKEN=... CB_CP_ACCESS_ID=... CB_CP_ACCESS_SECRET=... \\
    python3 tools/cf_break_glass.py --weights aws=0,gcp=100 --reason "GCS state backend unreachable"

The IDs are outputs of infra/live/global/30-traffic: keep a copy somewhere the incident can't reach. The next
plan of that stack shows drift until the same weights are committed to terraform.tfvars.json.
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request

API = "https://api.cloudflare.com/client/v4"
CELLS = {"aws", "gcp"}


def parse_weights(text: str) -> dict[str, int]:
    """The same three rules as variable "weights" in 30-traffic: an incident is no reason to break the warm floor."""
    try:
        weights = {cell: int(value) for cell, value in (pair.split("=") for pair in text.split(","))}
    except ValueError as bad:
        raise SystemExit(f"weights must look like aws=0,gcp=100: {bad}") from bad
    if set(weights) != CELLS:
        raise SystemExit(f"weights need exactly the keys {sorted(CELLS)}, got {sorted(weights)}")
    if sum(weights.values()) != 100:
        raise SystemExit(f"weights must sum to 100, got {sum(weights.values())}")
    if any(value != 0 and value < 10 for value in weights.values()):
        raise SystemExit("each cell must be 0 (drained) or at least 10 (warm floor)")
    return weights


def call(method: str, url: str, token: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, method=method, data=data,
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            answer = json.load(response)
    except urllib.error.HTTPError as refused:
        raise SystemExit(f"Cloudflare answered {refused.code}: {refused.read().decode(errors='replace')[:500]}") from refused
    if not answer.get("success", True):
        raise SystemExit(f"Cloudflare refused: {answer.get('errors')}")
    return answer


def record(api: str, token: str, weights: dict[str, int], drill_id: str | None) -> bool:
    """Best effort: an unreachable control plane must not stop the incident, so it warns and says what to do."""
    body = json.dumps({"weights": weights, "source": "break_glass", "drill_id": drill_id}).encode()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    if os.environ.get("CB_CP_ACCESS_ID"):  # the API is behind Access, which turns away anything without its token
        headers |= {"CF-Access-Client-Id": os.environ["CB_CP_ACCESS_ID"], "CF-Access-Client-Secret": os.environ.get("CB_CP_ACCESS_SECRET", "")}
    request = urllib.request.Request(f"{api}/traffic-changes", method="POST", data=body, headers=headers)
    try:
        urllib.request.urlopen(request, timeout=10).close()
        return True
    except OSError as error:
        print(f"WARNING: this change is not recorded ({error}). Add it to traffic_changes by hand.", file=sys.stderr)
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--weights", required=True, help="aws=0,gcp=100")
    parser.add_argument("--reason", required=True)
    parser.add_argument("--drill-id", help="the drill or evacuation this belongs to")
    parser.add_argument("--api", default=os.environ.get("CF_API_BASE", API), help=argparse.SUPPRESS)
    args = parser.parse_args()

    weights = parse_weights(args.weights)
    missing = [name for name in ("CF_API_TOKEN", "CF_ZONE_ID", "CF_LB_ID", "CF_POOL_IDS") if not os.environ.get(name)]
    if missing:
        raise SystemExit(f"not set: {', '.join(missing)}")
    token, pools = os.environ["CF_API_TOKEN"], json.loads(os.environ["CF_POOL_IDS"])
    if set(pools) != CELLS:
        raise SystemExit(f"CF_POOL_IDS needs exactly the keys {sorted(CELLS)}")

    url = f"{args.api}/zones/{os.environ['CF_ZONE_ID']}/load_balancers/{os.environ['CF_LB_ID']}"
    before = call("GET", url, token)["result"].get("random_steering")
    print(f"before: {json.dumps(before)}", file=sys.stderr)
    # The endpoint updates the fields it is given. Pool weights steer between clouds; origin weights never would.
    call("PATCH", url, token, {"random_steering": {"default_weight": 0, "pool_weights": {pools[cell]: share / 100 for cell, share in weights.items()}}})
    print(f"applied: {json.dumps(weights)}. Reason: {args.reason}", file=sys.stderr)

    if os.environ.get("CB_CP_API") and os.environ.get("CB_CP_TOKEN"):
        record(os.environ["CB_CP_API"], os.environ["CB_CP_TOKEN"], weights, args.drill_id)
    else:
        print("WARNING: CB_CP_API or CB_CP_TOKEN is not set: this change is not recorded.", file=sys.stderr)
    print("NEXT: commit the same weights to infra/live/global/30-traffic/terraform.tfvars.json, or the next plan reverts them,", file=sys.stderr)
    print("      and open a priority issue with the reason above.", file=sys.stderr)


if __name__ == "__main__":
    main()
