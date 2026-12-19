"""From what the control plane measured to a recommendation. Inputs come from GET /steering/inputs."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import numpy as np

from .recommender import Recommendation, Refused, build_model, recommend

MIN_DAYS = 21
MAX_AGE = timedelta(hours=72)
CLOUDS = ("aws", "gcp")


def usable_days(days: list[dict]) -> list[dict]:
    """Days on which both cells have a bill, requests and a p95. A day missing one side says nothing about a share."""
    return [d for d in days if all(d.get(c) and d[c].get("cost") is not None and d[c].get("requests") and d[c].get("p95_ms") is not None
                                   for c in CLOUDS)]


def decide(inputs: dict, reviewed: dict[str, int], now: datetime | None = None) -> tuple[Recommendation, dict]:
    """The recommendation, and the fitted numbers behind it. Raises Refused when there is nothing honest to say."""
    now = now or datetime.now(timezone.utc)
    if set(reviewed) != set(CLOUDS):
        raise Refused("the weights file must name exactly aws and gcp")
    applied = inputs.get("applied_weights")
    if applied != reviewed:
        raise Refused(f"the weights in force ({applied}) aren't the reviewed ones ({reviewed}): an evacuation or a change is in flight")
    if not inputs.get("billing_as_of"):
        raise Refused("no billing data from both clouds")
    as_of = date.fromisoformat(inputs["billing_as_of"])
    # A day's bill is complete at that day's end.
    age = now - datetime(as_of.year, as_of.month, as_of.day, tzinfo=timezone.utc) - timedelta(days=1)
    if age > MAX_AGE:
        raise Refused(f"billing data is {age.total_seconds() / 3600:.0f} h old, the limit is {MAX_AGE.total_seconds() / 3600:.0f} h")
    if inputs.get("unconverted"):
        raise Refused(f"costs in {', '.join(inputs['unconverted'])} with no recorded exchange rate: they can't be compared")
    for cloud in CLOUDS:
        if problem := inputs["capacity"][cloud].get("error"):
            raise Refused(f"{cloud} capacity: {problem}")
    days = usable_days(inputs["days"])
    if len(days) < MIN_DAYS:
        raise Refused(f"{len(days)} days with a bill, requests and latency for both cells, {MIN_DAYS} are needed")

    requests = {c: np.array([d[c]["requests"] for d in days], dtype=float) for c in CLOUDS}
    total = requests["aws"] + requests["gcp"]
    models = {c: build_model(c, requests[c], [d[c]["cost"] for d in days], requests[c] / total,
                             [d[c]["p95_ms"] for d in days], inputs["capacity"][c]["capacity_rps"]) for c in CLOUDS}
    # Both numbers are of the whole environment's traffic, so they agree unless one was read a moment later.
    peak = max(inputs["capacity"][c]["peak_rps_7d"] for c in CLOUDS)
    rec = recommend(models["aws"], models["gcp"], float(total.mean()), peak, reviewed["aws"] / 100,
                    last_direction=inputs.get("last_direction") or 0)
    fitted = {c: {"fixed_day": round(m.fixed_day, 2), "marginal_per_1k": round(m.marginal_per_req * 1000, 6),
                  "marginal_se_per_1k": round(m.marginal_se * 1000, 6), "capacity_rps": m.capacity_rps,
                  "observed_max_share": round(m.observed_max_share, 3), "distinct_shares": m.distinct_shares} for c, m in models.items()}
    return rec, {**fitted, "days": len(days), "peak_rps": peak, "currency": inputs["currency"]}


def proposed_weights(rec: Recommendation) -> dict[str, int]:
    aws = round(rec.w_aws * 100)
    return {"aws": aws, "gcp": 100 - aws}


def pr_body(rec: Recommendation, current: dict, model: dict, backtest: dict, as_of: str) -> str:
    new, unit = proposed_weights(rec), model["currency"]
    return "\n".join([
        f"**Weights:** aws {current['aws']} to {new['aws']}, gcp {current['gcp']} to {new['gcp']}.",
        f"**Estimated saving, variable cost only:** {rec.saving_month:,.0f} {unit} a month.",
        f"**What stops it going further:** {rec.binding}.",
        f"**Billing data as of:** {as_of}, {model['days']} days fitted.",
        f"**Policy backtest (synthetic history):** {backtest['scenarios']} scenarios, {backtest['violations']} SLO or capacity "
        f"violations, {backtest['reversals']} reversals.",
        "", *[f"- {reason}" for reason in rec.reasons], "",
        "| Cell | Fixed per day | Per 1,000 requests | Standard error | Capacity, RPS | Highest share seen |", "|---|---|---|---|---|---|",
        *[f"| {c} | {model[c]['fixed_day']:,.2f} | {model[c]['marginal_per_1k']:.4f} | {model[c]['marginal_se_per_1k']:.4f} "
          f"| {model[c]['capacity_rps']:.1f} | {model[c]['observed_max_share']:.0%} |" for c in CLOUDS],
        "", "Fixed cost (control plane, NAT, minimum nodes) doesn't move with the weights, so it isn't in the saving. "
        "Merging this applies it once a reviewer approves the traffic stack's plan.",
    ])
