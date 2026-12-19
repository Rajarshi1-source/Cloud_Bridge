"""Which weights would cost less, and is it safe to move there? Pure functions: no database, no network.

Average cost per request misleads, because each cell has a fixed cost that doesn't move with traffic. So each
cell's daily cost is fitted as F + v x requests, and only v decides. The answer is one of three things: a move, a
reason to stay, or (Refused) a reason this can't be answered at all. A person merges the pull request.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

import numpy as np

BUCKET = 0.05     # shares closer than this are the same weight plus noise, not two observations


class Refused(Exception):
    """The inputs can't support an answer. Never turned into "no change": that would read as "we looked"."""


@dataclass(frozen=True)
class CellModel:
    name: str
    fixed_day: float
    marginal_per_req: float
    capacity_rps: float
    p95_at: Callable[[float], float]    # traffic share (0..1) to predicted p95 ms
    marginal_se: float
    observed_max_share: float           # the most this cell carried in the window
    distinct_shares: int                # how many different weights the latency fit has seen


@dataclass
class Recommendation:
    w_aws: float
    saving_month: float
    binding: str
    reasons: list[str] = field(default_factory=list)


def fit_cost(requests: np.ndarray, cost: np.ndarray) -> tuple[float, float, float]:
    """(F, v, standard error of v), F and v clamped to 0. The error matters: day-to-day variation in traffic is all
    that identifies v, so flat traffic gives an estimate that is noise."""
    x, y = requests.astype(float), cost.astype(float)
    design = np.vstack([np.ones_like(x), x]).T
    coef, *_ = np.linalg.lstsq(design, y, rcond=None)
    residual = y - design @ coef
    variance = float(residual @ residual) / max(len(y) - 2, 1)
    covariance = variance * np.linalg.pinv(design.T @ design)
    return max(float(coef[0]), 0.0), max(float(coef[1]), 0.0), float(np.sqrt(max(covariance[1, 1], 0.0)))


def buckets(shares: np.ndarray) -> np.ndarray:
    return np.round(np.asarray(shares, dtype=float) / BUCKET).astype(int)


def fit_p95(shares: np.ndarray, p95: np.ndarray) -> Callable[[float], float]:
    """Pessimistic on purpose, because latency cliffs are convex: one point per bucket of shares, never falling as
    the share grows, and 1.5 times the last slope beyond the data."""
    keys = buckets(shares)
    groups = np.unique(keys)
    xs = np.array([shares[keys == k].mean() for k in groups])
    ys = np.maximum.accumulate(np.array([p95[keys == k].mean() for k in groups]))
    slope = max((ys[-1] - ys[-2]) / (xs[-1] - xs[-2]), 0.0) if len(xs) > 1 else 0.0

    def predict(share: float) -> float:
        if share <= xs[-1]:
            return float(np.interp(share, xs, ys))
        return float(ys[-1] + 1.5 * slope * (share - xs[-1]))
    return predict


def build_model(name: str, requests, cost, shares, p95, capacity_rps: float) -> CellModel:
    requests, cost, shares, p95 = (np.asarray(a, dtype=float) for a in (requests, cost, shares, p95))
    fixed, marginal, se = fit_cost(requests, cost)
    return CellModel(name, fixed, marginal, capacity_rps, fit_p95(shares, p95), se,
                     float(shares.max()), len(np.unique(buckets(shares))))


def recommend(aws: CellModel, gcp: CellModel, total_req_day: float, peak_rps: float, current_aws: float,
              floor: float = 0.10, max_step: float = 0.20, p95_slo_ms: float = 300.0, headroom: float = 1.2,
              min_saving_month: float = 500.0, min_saving_pct: float = 0.02, max_extrapolation: float = 0.10,
              z: float = 3.0, last_direction: int = 0, reversal_factor: float = 2.0) -> Recommendation:
    """last_direction: +1 if the recommender's last applied change raised AWS's share, -1 if it lowered it, else 0.

    z is 3, not the usual 2: the test runs every week on overlapping data, so false alarms add up. At equal costs, 2 moved
    traffic in 22% of 200 nine-week replays and 3 in 2%, for the same saving wherever the difference was real."""
    if current_aws < floor - 1e-9 or current_aws > 1 - floor + 1e-9:
        # 0 is how an evacuation leaves a cell. Failback brings it back, after someone knows why it was drained.
        raise Refused("a cell is drained: failback restores it, not a cost model")
    if min(aws.distinct_shares, gcp.distinct_shares) < 3:
        max_step = min(max_step, 0.10)          # a big jump on a thin latency fit is how whiplash starts

    def var_cost(w: float) -> float:
        return total_req_day * (w * aws.marginal_per_req + (1 - w) * gcp.marginal_per_req)

    def unsafe(w: float) -> str | None:
        if w * peak_rps > aws.capacity_rps / headroom or (1 - w) * peak_rps > gcp.capacity_rps / headroom:
            return "capacity headroom"
        if aws.p95_at(w) > p95_slo_ms or gcp.p95_at(1 - w) > p95_slo_ms:
            return "latency SLO"
        return None

    def violation(w: float, stepped: bool = True) -> str | None:
        if w < floor - 1e-9 or w > 1 - floor + 1e-9:
            return "warm floor"
        if stepped and abs(w - current_aws) > max_step + 1e-9:
            return "max weekly step"
        if found := unsafe(w):
            return found
        if w > aws.observed_max_share + max_extrapolation + 1e-9 or (1 - w) > gcp.observed_max_share + max_extrapolation + 1e-9:
            return "outside observed range"     # the latency model knows nothing out there
        return None

    grid = [round(w, 2) for w in np.arange(floor, 1 - floor + 1e-9, 0.01).tolist()]

    # Safety before cost, and before the weekly step too: the step prevents whiplash, and must not hold an unsafe split.
    if reason := unsafe(current_aws):
        safe = [w for w in grid if violation(w, stepped=False) is None]
        if not safe:
            return Recommendation(current_aws, 0.0, "infeasible", [
                f"today's weights violate {reason}, and no weight in reach satisfies every constraint: look at capacity first"])
        return Recommendation(min(safe, key=lambda w: abs(w - current_aws)), 0.0, f"safety: {reason}",
                              [f"today's weights violate {reason}: moved for safety, not cost"])

    per_1k = f"marginal cost per 1,000 requests: aws {aws.marginal_per_req * 1000:.4f}, gcp {gcp.marginal_per_req * 1000:.4f}"
    difference = abs(aws.marginal_per_req - gcp.marginal_per_req)
    noise = z * float(np.hypot(aws.marginal_se, gcp.marginal_se))
    if difference <= noise:
        return Recommendation(current_aws, 0.0, "not significant", [
            per_1k, f"the difference, {difference * 1000:.4f}, is within {z:g} standard errors ({noise * 1000:.4f})"])

    best = min((w for w in grid if violation(w) is None), key=lambda w: (var_cost(w), abs(w - current_aws)), default=current_aws)
    cheaper = 1 if aws.marginal_per_req < gcp.marginal_per_req else -1
    binding = violation(round(best + 0.01 * cheaper, 2)) or "none"
    base, reasons = var_cost(current_aws), [per_1k]
    saving = (base - var_cost(best)) * 30
    threshold = max(min_saving_month, min_saving_pct * base * 30)
    direction = (best > current_aws) - (best < current_aws)
    if direction == 0:
        return Recommendation(current_aws, 0.0, binding, reasons + [f"already as far towards the cheaper cell as {binding} allows"])
    if last_direction and direction == -last_direction:
        threshold *= reversal_factor
        reasons.append(f"this reverses the last change, so the saving must clear {reversal_factor:g} times the usual threshold")
    if saving < threshold:
        return Recommendation(current_aws, 0.0, "hysteresis", reasons + [
            f"{saving:,.0f} a month is below the threshold of {threshold:,.0f}"])
    return Recommendation(best, saving, binding, reasons)
