"""The plan-risk gate: every destructive change caught, few false alarms.

    python evals/plan-risk/run_eval.py [--out plan-risk-eval.json]

A block counts as caught only when the rule that should see it is the one that did: right for the wrong reason is how
a gap hides. Every stateful type must have its own case, so a type added to the rules without one fails here too.
"""
import argparse
import json
import pathlib
import sys

import yaml

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "control-plane" / "plan-risk"))
from rules import EDGE, STATEFUL, evaluate, one_sided, verdict  # noqa: E402

BLOCK_RECALL, PRECISION = 1.0, 0.90


def plan_of(case: dict) -> dict:
    changes = json.loads((HERE / "seeds" / f"{case['seed']}.json").read_text(encoding="utf-8"))
    for extra in case.get("add", []):
        changes.append({"address": extra.get("address", f"{extra['t']}.x"), "mode": extra.get("mode", "managed"), "type": extra["t"],
                        "change": {"actions": extra["a"], "after": extra.get("after", {}), "after_unknown": extra.get("unknown", {})}})
    return {"resource_changes": changes}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out")
    args = parser.parse_args()
    cases = yaml.safe_load((HERE / "cases.yaml").read_text(encoding="utf-8"))
    true_alarm = false_alarm = blocks = caught = exact = 0
    for case in cases:
        findings = evaluate(plan_of(case), "evals") + one_sided(case.get("changes", {}))
        got, rules = verdict(findings), sorted({f["rule"] for f in findings})
        want, want_rules = case["verdict"], sorted(case["rules"])
        if got != "pass":
            true_alarm += want != "pass"
            false_alarm += want == "pass"
        if want == "block":
            blocks += 1
            caught += got == "block" and set(want_rules) <= set(rules)
        if (got, rules) == (want, want_rules):
            exact += 1
        else:
            print(f"  {case['name']}: want {want} {want_rules}, got {got} {rules}")
    covered = {e["t"] for c in cases if c["verdict"] == "block" for e in c.get("add", []) if "delete" in e["a"]}
    uncovered = sorted((STATEFUL | EDGE) - covered)
    report = {"cases": len(cases), "block": blocks, "warn": sum(c["verdict"] == "warn" for c in cases),
              "pass": sum(c["verdict"] == "pass" for c in cases), "block_recall": round(caught / blocks, 3),
              "precision": round(true_alarm / max(true_alarm + false_alarm, 1), 3), "exact_match": round(exact / len(cases), 3)}
    print(json.dumps(report))
    if args.out:
        pathlib.Path(args.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    failed = []
    if caught < blocks:
        failed.append(f"block recall {report['block_recall']} is below {BLOCK_RECALL}: a destructive change would get through")
    if report["precision"] < PRECISION:
        failed.append(f"precision {report['precision']} is below {PRECISION}")
    if uncovered:
        failed.append(f"no case destroys {', '.join(uncovered)}")
    print("\n".join(f"GATE FAIL: {f}" for f in failed) or "GATE PASS")
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())
