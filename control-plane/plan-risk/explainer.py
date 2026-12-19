"""Optional, and off unless CB_LLM_BASE_URL, CB_LLM_MODEL and CB_LLM_API_KEY are all set: three plain sentences beside
the rules' findings, from any endpoint that speaks the OpenAI chat format. It never sees a value from the plan, only
addresses and actions, and never changes a verdict. Anything wrong, slow or invented means no sentence at all."""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.request

SYSTEM = ("You summarise a Terraform plan for a reviewer in at most three plain sentences. Name only resource addresses that "
          "appear in the input. Don't give a verdict or advice: the rules already did.")
ADDRESS = re.compile(r"(?:[A-Za-z_][\w-]*(?:\[[^\]\s]+\])?\.)+[A-Za-z_][\w-]*(?:\[[^\]\s]+\])?")
RESOURCE_TYPE = re.compile(r"^(?:aws|google|cloudflare|random|tls|helm|kubernetes|terraform)_[a-z0-9_]+$")


def faithful(text: str, addresses: set[str]) -> bool:
    """True only if every address the text names is in the plan."""
    for mention in ADDRESS.findall(text):
        parts = re.sub(r"\[[^\]]*\]", "", mention).split(".")
        if parts[0] != "module" and not any(RESOURCE_TYPE.match(p) for p in parts):
            continue          # a file name or an abbreviation
        if not any(a == mention or a.endswith("." + mention) or a.startswith((mention + ".", mention + "[")) for a in addresses):
            return False
    return True


def complete(user: str, timeout: float) -> str:
    request = urllib.request.Request(
        os.environ["CB_LLM_BASE_URL"].rstrip("/") + "/chat/completions",
        headers={"Authorization": f"Bearer {os.environ['CB_LLM_API_KEY']}", "Content-Type": "application/json"},
        data=json.dumps({"model": os.environ["CB_LLM_MODEL"],
                         "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]}).encode())
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)["choices"][0]["message"]["content"]


def explain(plan: dict, findings: list[dict], timeout: float = 10.0) -> str | None:
    if not all(os.environ.get(k) for k in ("CB_LLM_BASE_URL", "CB_LLM_MODEL", "CB_LLM_API_KEY")):
        return None
    changes = [{"address": r["address"], "actions": r["change"]["actions"]} for r in plan.get("resource_changes") or []
               if r["change"]["actions"] not in (["no-op"], ["read"])]
    try:
        text = complete(json.dumps({"findings": findings, "changes": changes[:80]}), timeout)
        if not isinstance(text, str) or not text.strip() or not faithful(text, {c["address"] for c in changes}):
            return None
    except Exception as error:      # any endpoint, any failure: the rules' answer stands alone
        print(f"explainer: no summary ({type(error).__name__})", file=sys.stderr)
        return None
    return re.sub(r"[<>@`]", "", " ".join(text.split()))[:600]      # it ends up in a comment
