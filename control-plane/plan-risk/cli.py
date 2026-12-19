#!/usr/bin/env python3
"""One plan's verdict, for the pull request's comment and the apply job:

    python3 control-plane/plan-risk/cli.py plan.json --stack infra/live/aws-budget/10-foundation > risk.json

Exits 2 on anything that isn't a whole plan: a file nobody could read must never look like a pass.
"""
import argparse
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from explainer import explain  # noqa: E402
from rules import evaluate, verdict  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("plan", type=pathlib.Path)
    parser.add_argument("--stack", required=True)
    args = parser.parse_args()
    try:
        plan = json.loads(args.plan.read_text(encoding="utf-8"))
        if "format_version" not in plan or "terraform_version" not in plan:
            raise ValueError("not `terraform show -json` output")
        if plan.get("errored"):
            raise ValueError("the plan itself failed, so it is incomplete")
        findings = evaluate(plan, args.stack)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        print(f"plan-risk: {args.plan}: {error}", file=sys.stderr)
        return 2
    print(json.dumps({"stack": args.stack, "verdict": verdict(findings), "findings": findings, "explanation": explain(plan, findings)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
