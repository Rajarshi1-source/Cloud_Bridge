"""The arithmetic and the wording of a drill: no database or Prometheus here, so tests can pin both."""
from __future__ import annotations

from datetime import datetime
from typing import Any


def cloud_of(cell: str) -> str:
    return cell.split("-")[1]


def halfway(original: dict[str, int], from_cell: str, to_cell: str) -> dict[str, int]:
    """The first move back from an evacuated cell: half of its old share, and never under the warm floor,
    which would be a weight Terraform refuses."""
    source, target = cloud_of(from_cell), cloud_of(to_cell)
    share = original.get(source, 0) // 2
    share = max(share, 10) if original.get(source, 0) else 0
    return {source: share, target: 100 - share}


def shift_seconds(started: datetime | None, steps: list[dict]) -> int | None:
    """From the first weight change to the end of the last gated step. Unstarted is no number, not zero."""
    moved = [s for s in steps if s["decision"] != "hold"]
    return int((moved[-1]["at"] - started).total_seconds()) if started and moved else None


def _value(value: Any, unit: str = "") -> str:
    if value is None:
        return "not measured"
    return f"{float(value):.2f}{unit}" if isinstance(value, float) or hasattr(value, "quantize") else f"{value}{unit}"


def report(drill: dict, steps: list[dict]) -> str:
    """Every number here was recorded while the drill ran. What wasn't says so; nothing defaults to 0."""
    lines = [
        f"# Drill report: {drill['from_cell']} to {drill['to_cell']}",
        "",
        f"- **Outcome:** {drill['outcome']} ({drill['mode']})",
        f"- **Environment:** {drill['env']}",
        f"- **Started:** {drill['started_at']:%Y-%m-%d %H:%M:%S} UTC",
        f"- **Finished:** {drill['finished_at']:%Y-%m-%d %H:%M:%S} UTC" if drill.get("finished_at") else "- **Finished:** still running",
        f"- **Drill id:** `{drill['id']}`",
        "",
        "## Measured",
        "",
        "| What | Value |",
        "|---|---|",
        f"| Capacity ratio before the shift | {_value(drill.get('capacity_ratio'))} |",
        f"| Capacity ratio after pre-warm | {_value(drill.get('capacity_ratio_after_prewarm'))} |",
        f"| Pre-warm | {_value(drill.get('prewarm_seconds'), ' s')} |",
        f"| Shift, first weight change to last gated step | {_value(drill.get('shift_seconds'), ' s')} |",
        f"| Failback | {_value(drill.get('failback_seconds'), ' s')} |",
        f"| Highest burn rate on the receiving cell | {_value(drill.get('burn_rate_max'))} |",
        f"| Gateway requests during the drill | {_value(drill.get('requests_during'))} |",
        f"| Gateway 5xx during the drill | {_value(drill.get('errors_during'))} |",
        "",
        "## Steps",
        "",
    ]
    if steps:
        lines += ["| # | Weights | Burn rate | p95 | Decision | At (UTC) |", "|---|---|---|---|---|---|"]
        for step in steps:
            weights = ", ".join(f"{k} {v}" for k, v in sorted(step["weights"].items()))
            lines.append(f"| {step['seq']} | {weights} | {_value(step['burn_rate'])} | {_value(step['p95_ms'], ' ms')} "
                         f"| {step['decision']} | {step['at']:%H:%M:%S} |")
    else:
        lines.append("No traffic moved: the drill stopped before its first step.")
    if drill["env"] == "local":
        lines += ["", "## What this does and doesn't prove", "",
                  "This ran on the local twin: two k3s cells on one machine behind a Traefik stand-in for Cloudflare, "
                  "whose monitor runs every 10 s rather than 60 s. It proves the saga, the gates and the compensation. "
                  "It says nothing about Cloudflare's own timing, or about a real cloud's capacity."]
    return "\n".join(lines) + "\n"
