"""Which weights the allocator divides stock by. Kept apart from the adapters: it needs no database driver."""
from __future__ import annotations

import json
import urllib.request

TIMEOUT_SECONDS = 5


def current_weights(from_file: dict[str, int], cp_api: str | None, token: str | None, fetch=None) -> dict[str, int]:
    """The weights in force. An evacuation applies its weights before Git has them, and a cell taking all
    the traffic with 30% of the stock would sell out half way through, so the last applied change wins.
    The file answers whenever the control plane can't: this path must never stop leases being granted."""
    if not cp_api or not token:
        return from_file
    try:
        if fetch is None:
            request = urllib.request.Request(f"{cp_api}/traffic-changes?limit=1", headers={"Authorization": f"Bearer {token}"})
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                answer = json.load(response)
        else:
            answer = fetch()
        weights = answer["changes"][0]["weights"]
    except (OSError, ValueError, KeyError, IndexError):
        return from_file
    return weights if set(weights) == set(from_file) and sum(weights.values()) == 100 else from_file
