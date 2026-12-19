"""The recommender's gate: replay it week by week and grade it against the truth, never against its own predictions.

    python evals/steering/backtest.py [--out steering-backtest.json] [--update-baseline]

Fails on any SLO or capacity violation, a move the wrong way (or any move under pure noise), a reversal, or a saving
more than 20% below baseline.json. A change that lowers the saving on purpose updates the baseline in the same PR,
where a reviewer sees it. Costs here are synthetic: no saving in this file is a claim about a cloud.
"""
import argparse
import json
import pathlib
import sys

import numpy as np
import yaml

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1] / "control-plane" / "steering"), str(HERE)]
from generate import simulate_day, total_requests, true_p95  # noqa: E402
from steering.recommender import build_model, recommend  # noqa: E402

P95_SLO, HEADROOM, REGRESSION_LIMIT = 300.0, 1.2, 0.20
WARMUP_DAYS, START, REQUESTS_DAY, PEAK_RPS = 28, 0.70, 2_000_000, 60
SEEDS = range(11, 111)    # one seed passes or fails by luck: the first version of the policy passed on 11 and moved on noise in 22%


def run(scenario: dict, seed: int) -> dict:
    rng = np.random.default_rng(seed)
    cells, noise, w = scenario["cells"], scenario["noise"], START
    history = {"aws": [], "gcp": []}

    def live(day: int, weight: float) -> dict[str, dict]:
        # Affinity and chance put the observed share a point or so off the weight, every day.
        share = float(np.clip(weight + rng.normal(0, 0.01), 0.01, 0.99))
        total = total_requests(REQUESTS_DAY, day)
        result = {}
        for name, s in (("aws", share), ("gcp", 1 - share)):
            result[name] = {**simulate_day(rng, cells[name], s, total, noise), "share": s}
            history[name].append(result[name])
        return result

    for day in range(WARMUP_DAYS):            # a few points of wobble, as drills and steps leave behind
        live(day, START + 0.05 * np.sin(day / 3))

    policy = static = 0.0
    violations = reversals = last = 0
    shares = []
    for week in range((scenario["days"] - WARMUP_DAYS) // 7):
        models = {}
        for name in ("aws", "gcp"):
            window = history[name][-WARMUP_DAYS:]
            models[name] = build_model(name, *([d[k] for d in window] for k in ("requests", "cost", "share", "p95_ms")), cells[name]["capacity_rps"])
        answer = recommend(models["aws"], models["gcp"], REQUESTS_DAY, PEAK_RPS, w, last_direction=last)
        if abs(answer.w_aws - w) > 1e-9:
            direction = 1 if answer.w_aws > w else -1
            reversals += last != 0 and direction != last
            last = direction
        w = answer.w_aws
        shares.append(round(w, 2))
        for name, share in (("aws", w), ("gcp", 1 - w)):
            truth = cells[name]
            violations += true_p95(truth["p95_base_ms"], truth["p95_knee_share"], share) > P95_SLO
            violations += share * PEAK_RPS > truth["capacity_rps"] / HEADROOM + 1e-9
        for day in range(7):
            number = WARMUP_DAYS + week * 7 + day
            today = live(number, w)
            policy += sum(cells[n]["marginal_per_1k"] / 1000 * today[n]["requests"] for n in cells)
            total = total_requests(REQUESTS_DAY, number)
            static += total / 1000 * (START * cells["aws"]["marginal_per_1k"] + (1 - START) * cells["gcp"]["marginal_per_1k"])
    return {"final_aws_share": shares[-1], "violations": int(violations), "reversals": int(reversals),
            "saving_vs_static_pct": 100 * (1 - policy / static), "shares": shares}


def problems(scenario: dict, results: list[dict], before: dict | None) -> list[str]:
    expect, found = scenario["expect"], []
    finals = [r["final_aws_share"] for r in results]
    if n := sum(r["violations"] for r in results):
        found.append(f"{n} SLO or capacity violations")
    if n := sum(r["reversals"] for r in results):
        found.append(f"{n} reversals: the policy oscillates")
    direction = expect.get("direction")
    wrong = [f for f in finals if (direction == "towards_gcp" and f > START) or (direction == "towards_aws" and f < START)]
    if wrong:
        found.append(f"expected {direction}, ended at aws {wrong[0]} on {len(wrong)} seeds")
    if direction in ("towards_gcp", "towards_aws") and float(np.mean([abs(f - START) < 1e-9 for f in finals])) > 0.10:
        found.append("never moved on more than 10% of seeds, though the difference is real")
    moved = float(np.mean([any(abs(s - START) > 1e-9 for s in r["shares"]) for r in results]))
    if moved > expect.get("max_moved", 1):
        found.append(f"moved on noise in {moved:.0%} of seeds, the limit is {expect['max_moved']:.0%}")
    wrong_way = float(np.mean([f > START for f in finals]))
    if wrong_way > expect.get("max_wrong_way", 1):
        found.append(f"moved to the dearer cell in {wrong_way:.0%} of seeds, the limit is {expect['max_wrong_way']:.0%}")
    if "max_gcp_share" in expect and 1 - min(finals) > expect["max_gcp_share"] + 1e-9:
        found.append(f"gcp reached {1 - min(finals):.2f}, the limit is {expect['max_gcp_share']}")
    saving = float(np.mean([r["saving_vs_static_pct"] for r in results]))
    if before and before["saving_vs_static_pct"] > 0.5 and saving < before["saving_vs_static_pct"] * (1 - REGRESSION_LIMIT):
        found.append(f"saving fell from {before['saving_vs_static_pct']}% to {saving:.2f}%")
    return found


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="steering-backtest.json")
    parser.add_argument("--update-baseline", action="store_true")
    args = parser.parse_args()
    scenarios = yaml.safe_load((HERE / "scenarios.yaml").read_text(encoding="utf-8"))
    path = HERE / "baseline.json"
    baseline = {} if args.update_baseline or not path.exists() else json.loads(path.read_text(encoding="utf-8"))
    summary, failed = {}, False
    for scenario in scenarios:
        results = [run(scenario, seed) for seed in SEEDS]
        found = problems(scenario, results, baseline.get(scenario["name"]))
        failed |= bool(found)
        finals = [r["final_aws_share"] for r in results]
        row = {"saving_vs_static_pct": round(float(np.mean([r["saving_vs_static_pct"] for r in results])), 2),
               "final_aws_share": [min(finals), max(finals)], "violations": sum(r["violations"] for r in results),
               "reversals": sum(r["reversals"] for r in results)}
        summary[scenario["name"]] = row
        print(f"{'FAIL' if found else 'ok':4} {scenario['name']:<38} saving {row['saving_vs_static_pct']:>6}%  final aws {min(finals):.2f} to {max(finals):.2f}  {'; '.join(found)}")
    total = {"scenarios": len(scenarios), "seeds": len(SEEDS), "violations": sum(r["violations"] for r in summary.values()),
             "reversals": sum(r["reversals"] for r in summary.values()), "passed": not failed}
    pathlib.Path(args.out).write_text(json.dumps({"summary": total, "scenarios": summary}, indent=2), encoding="utf-8")
    if args.update_baseline and not failed:
        path.write_text(json.dumps({k: {"saving_vs_static_pct": v["saving_vs_static_pct"]} for k, v in summary.items()}, indent=2) + "\n", encoding="utf-8", newline="\n")
    print("GATE FAIL" if failed else f"GATE PASS: {len(scenarios)} scenarios x {len(SEEDS)} seeds")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
