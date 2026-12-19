#!/usr/bin/env python3
"""Does this pull request's plan risk let it through? Writes <artifacts>/gate.json, and records every verdict.

    python3 control-plane/plan-risk/gate.py <artifacts> --pr 34 --events events.json --readable-since 2026-12-19T10:00:00Z

A block passes only with the allow-destructive label, and the label covers only what its author could have read: one
put on before a plan of the newest commit had finished doesn't count. Who applied it goes into the comment, and into
plan_risk_reports once CB_CP_URL is set. If it can't be recorded there, the override doesn't stand.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import urllib.request

LABEL = "allow-destructive"


def override(events: list[dict], readable_since: str) -> dict | None:
    """The label as it stands now, if it was applied after the plan could be read. ISO-8601 UTC times compare as text."""
    last = max((e for e in events if e.get("event") in ("labeled", "unlabeled") and (e.get("label") or {}).get("name") == LABEL),
               key=lambda e: (e["created_at"], e.get("id", 0)), default=None)
    if last is None or last["event"] == "unlabeled" or not readable_since or last["created_at"] <= readable_since:
        return None
    return {"approver": last["actor"]["login"], "at": last["created_at"]}


def collect(root: pathlib.Path) -> list[dict]:
    """Every planned stack with its verdict. A planned stack without one is "missing", which blocks and can't be overridden."""
    stacks = []
    for directory in sorted(p for p in root.iterdir() if p.is_dir() and p.name.startswith("report-")):
        report = json.loads((directory / "report.json").read_text(encoding="utf-8"))
        if report.get("status") != "planned":
            continue
        try:
            risk = json.loads((directory / "risk.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            risk = {"verdict": "missing", "findings": []}
        stacks.append({"stack": report["stack"], "plan_sha256": report["plan_sha256"], **{k: risk[k] for k in ("verdict", "findings")}})
    return stacks


def decide(stacks: list[dict], allowed: dict | None) -> dict:
    blocked = [s["stack"] for s in stacks if s["verdict"] == "block"]
    missing = [s["stack"] for s in stacks if s["verdict"] == "missing"]
    used = allowed if blocked else None
    return {"blocked": blocked, "missing": missing, "override": used, "passed": not missing and (not blocked or used is not None)}


def record(stacks: list[dict], gate: dict, pr: int) -> None:
    for s in (s for s in stacks if s["verdict"] != "missing"):
        overridden = s["verdict"] == "block" and gate["override"] is not None
        body = {"pr_number": pr, "stack": s["stack"], "plan_sha256": s["plan_sha256"], "verdict": s["verdict"], "findings": s["findings"],
                "overridden": overridden, "approver": gate["override"]["approver"] if overridden else None}
        request = urllib.request.Request(
            os.environ["CB_CP_URL"].rstrip("/") + "/plan-risk/reports", data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {os.environ['CB_CP_TOKEN']}", "User-Agent": "cloudbridge-plan-risk",
                     "CF-Access-Client-Id": os.environ.get("CB_CP_ACCESS_ID", ""), "CF-Access-Client-Secret": os.environ.get("CB_CP_ACCESS_SECRET", "")})
        with urllib.request.urlopen(request, timeout=30):
            pass


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("artifacts", type=pathlib.Path)
    parser.add_argument("--pr", type=int, required=True)
    parser.add_argument("--events", type=pathlib.Path, required=True)
    parser.add_argument("--readable-since", default="", help="when the first finished plan of this commit was posted, empty if none was")
    args = parser.parse_args()
    stacks = collect(args.artifacts)
    gate = decide(stacks, override(json.loads(args.events.read_text(encoding="utf-8")), args.readable_since))
    gate["recorded"] = False
    if os.environ.get("CB_CP_URL") and stacks:
        try:
            record(stacks, gate, args.pr)
            gate["recorded"] = True
        except OSError as error:
            print(f"plan-risk: couldn't record the verdicts: {error}", file=sys.stderr)
            if gate["override"]:
                gate.update(passed=False, unrecorded=True)
    (args.artifacts / "gate.json").write_text(json.dumps(gate), encoding="utf-8")
    print(json.dumps(gate))
    return 0          # the comment is posted first; the workflow fails on gate.json afterwards


if __name__ == "__main__":
    sys.exit(main())
