"""The weekly job, run by .github/workflows/steer.yml:

    python -m steering propose --weights infra/live/global/30-traffic/terraform.tfvars.json --backtest b.json --out DIR
    python -m steering record --out DIR [--pr-url URL]

propose reads the control plane and writes DIR/decision.json, and only when it proposes a move, DIR/body.md and the
new weights into the file. It never applies anything. Exit 0: a decision, including "no change". Exit 3: refused,
because the data can't support one. CB_CP_URL and CB_CP_TOKEN, plus CB_CP_ACCESS_ID/SECRET behind Cloudflare Access.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import urllib.error
import urllib.request

from .recommender import Refused
from .weekly import decide, pr_body, proposed_weights


def call(path: str, body: dict | None = None) -> dict:
    headers = {"Authorization": f"Bearer {os.environ['CB_CP_TOKEN']}", "Content-Type": "application/json",
               "User-Agent": "cloudbridge-steering"}
    if os.environ.get("CB_CP_ACCESS_ID"):
        headers |= {"CF-Access-Client-Id": os.environ["CB_CP_ACCESS_ID"], "CF-Access-Client-Secret": os.environ["CB_CP_ACCESS_SECRET"]}
    request = urllib.request.Request(os.environ["CB_CP_URL"].rstrip("/") + path, headers=headers,
                                     data=None if body is None else json.dumps(body).encode())
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def propose(args) -> int:
    weights_file, out = pathlib.Path(args.weights), pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    document = json.loads(weights_file.read_text(encoding="utf-8"))
    current = document["weights"]
    try:
        inputs = call("/steering/inputs")
        rec, model = decide(inputs, current)
    except urllib.error.HTTPError as error:      # 409 carries the reason it can't be answered
        detail = error.read().decode("utf-8", "replace")[:300]
        print(f"refused: the control plane answered {error.code}: {detail}")
        return 3 if error.code == 409 else 1
    except Refused as refused:
        print(f"refused: {refused}")
        return 3
    backtest = json.loads(pathlib.Path(args.backtest).read_text(encoding="utf-8"))["summary"]
    new = proposed_weights(rec)
    decision = {"current_weights": current, "proposed": new, "est_saving_inr_month": round(rec.saving_month, 2),
                "binding_constraint": rec.binding, "model": {**model, "reasons": rec.reasons}, "backtest": backtest,
                "data_as_of": f"{inputs['billing_as_of']}T00:00:00Z"}
    (out / "decision.json").write_text(json.dumps(decision, indent=2), encoding="utf-8")
    print(f"aws {current['aws']} to {new['aws']}: {rec.binding}. " + " ".join(f"{r}." for r in rec.reasons))
    if new == current:
        return 0
    (out / "body.md").write_text(pr_body(rec, current, model, backtest, inputs["billing_as_of"]) + "\n", encoding="utf-8")
    weights_file.write_text(json.dumps({**document, "weights": new}, indent=2) + "\n", encoding="utf-8", newline="\n")
    return 0


def record(args) -> int:
    decision = json.loads((pathlib.Path(args.out) / "decision.json").read_text(encoding="utf-8"))
    print(call("/steering/recommendations", {**decision, "pr_url": args.pr_url or None})["id"])
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="steering")
    sub = parser.add_subparsers(dest="job", required=True)
    p = sub.add_parser("propose")
    p.add_argument("--weights", required=True)
    p.add_argument("--backtest", required=True)
    p.add_argument("--out", required=True)
    r = sub.add_parser("record")
    r.add_argument("--out", required=True)
    r.add_argument("--pr-url")
    args = parser.parse_args()
    return {"propose": propose, "record": record}[args.job](args)


if __name__ == "__main__":
    sys.exit(main())
