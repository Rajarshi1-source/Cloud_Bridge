"""Synthetic history with known ground truth: cost = F + v x requests, p95 flat up to a knee and steep beyond it."""
import numpy as np


def true_p95(base_ms: float, knee: float, share: float) -> float:
    return base_ms if share <= knee else base_ms + 9000 * (share - knee) ** 1.5


def total_requests(base: float, day: int) -> float:
    """A week's rise and fall, 25% either way: without it nothing would identify the marginal cost."""
    return base * (1 + 0.25 * np.sin(2 * np.pi * day / 7))


def simulate_day(rng, cell: dict, share: float, total: float, noise: float) -> dict:
    requests = total * share
    cost = (cell["fixed_day"] + cell["marginal_per_1k"] / 1000 * requests) * (1 + rng.normal(0, noise))
    p95 = true_p95(cell["p95_base_ms"], cell["p95_knee_share"], share) * (1 + rng.normal(0, noise / 2))
    return {"requests": requests, "cost": max(cost, 0.0), "p95_ms": p95}
