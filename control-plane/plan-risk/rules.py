"""Which plans a person must look at twice. Rules decide; nothing else may change a verdict.

A missed destructive change is the one error this can't make, so evals/plan-risk pins the recall on "block" at 1.0.
Reads `terraform show -json` output and reports addresses and reasons only: never a value from the plan.
"""
from __future__ import annotations

import ipaddress
import json

# Deleting or replacing one of these loses data. The two VMs are here because a budget cell's Postgres, and the
# control plane's, live on their disks.
STATEFUL = {
    "aws_db_instance", "aws_rds_cluster", "aws_elasticache_replication_group", "aws_s3_bucket", "aws_eks_cluster",
    "aws_instance", "aws_ebs_volume", "aws_dynamodb_table", "aws_kms_key",
    "google_sql_database_instance", "google_sql_database", "google_memorystore_instance", "google_storage_bucket",
    "google_container_cluster", "google_compute_instance", "google_compute_disk", "google_kms_crypto_key",
}
# Every user of both clouds goes through it.
EDGE = {"cloudflare_load_balancer"}
WEB_PORTS = {80, 443}
WORLD_PREFIX = 8          # shorter than this is the internet, however it is cut up: 0.0.0.0/1 plus 128.0.0.0/1 is 0.0.0.0/0
LARGE_CHANGE = 40
IAM_POLICIES = {"aws_iam_policy", "aws_iam_role_policy", "aws_iam_user_policy", "aws_iam_group_policy"}
IAM_ATTACHMENTS = {"aws_iam_role_policy_attachment", "aws_iam_user_policy_attachment", "aws_iam_group_policy_attachment"}
IAM_PROJECT = {"google_project_iam_member", "google_project_iam_binding"}


def as_list(value) -> list:
    return [] if value is None else value if isinstance(value, list) else [value]


def world_open(*cidrs) -> bool:
    for cidr in (c for group in cidrs for c in as_list(group)):
        try:
            if ipaddress.ip_network(cidr, strict=False).prefixlen < WORLD_PREFIX:
                return True
        except ValueError:
            return True       # unreadable is not the same as narrow
    return False


def only_web(low, high) -> bool:
    """One web port and nothing beside it: 443 to 65535 also begins at 443."""
    try:
        low, high = int(low), int(high if high is not None else low)
    except (TypeError, ValueError):
        return False          # no ports means every port
    return low == high and low in WEB_PORTS


def ingress(rtype: str, after: dict, unknown: dict) -> str | None:
    """Why this opens a port to the world, or None."""
    if rtype in ("aws_vpc_security_group_ingress_rule", "aws_security_group_rule"):
        if after.get("type", "ingress") != "ingress":
            return None
        rules = [(after, unknown)]
    elif rtype == "aws_security_group":
        # Wholly unknown only means there are no inline rules: the provider computes it on every create.
        hidden = unknown.get("ingress") if isinstance(unknown.get("ingress"), list) else []
        rules = [(r, hidden[i] if i < len(hidden) else {}) for i, r in enumerate(as_list(after.get("ingress")))]
    elif rtype == "google_compute_firewall":
        if after.get("direction") == "EGRESS" or after.get("disabled") or not after.get("allow"):
            return None
        if True in as_list(unknown.get("source_ranges")):
            return "unknown"
        if not world_open(after.get("source_ranges")):
            return None
        for allow in after["allow"]:
            ports = as_list(allow.get("ports"))
            if not ports or not all(only_web(*(str(p).split("-") + [None])[:2]) for p in ports):
                return "open"
        return None
    else:
        return None
    for rule, hidden in rules:
        if any(hidden.get(k) is True or True in as_list(hidden.get(k)) for k in ("cidr_ipv4", "cidr_ipv6", "cidr_blocks", "ipv6_cidr_blocks")):
            return "unknown"
        if world_open(rule.get("cidr_ipv4"), rule.get("cidr_ipv6"), rule.get("cidr_blocks"), rule.get("ipv6_cidr_blocks")) \
                and not only_web(rule.get("from_port"), rule.get("to_port")):
            return "open"
    return None


def broad_iam(rtype: str, after: dict) -> str | None:
    if rtype in IAM_POLICIES and after.get("policy"):
        try:
            document = json.loads(after["policy"]) if isinstance(after["policy"], str) else after["policy"]
        except ValueError:
            return "a policy that isn't JSON"
        for statement in as_list(document.get("Statement")):
            if statement.get("Effect") != "Allow":
                continue
            if "NotAction" in statement:
                return "Allow on everything but a list (NotAction)"
            if wide := {"*", "*:*", "iam:*"} & set(as_list(statement.get("Action"))):
                return f"Allow on Action {sorted(wide)[0]}"
    if rtype in IAM_ATTACHMENTS and str(after.get("policy_arn", "")).endswith("/AdministratorAccess"):
        return "AdministratorAccess"
    if rtype in IAM_PROJECT and after.get("role") in ("roles/owner", "roles/editor"):
        return after["role"]
    return None


def evaluate(plan: dict, stack: str) -> list[dict]:
    found: list[dict] = []

    def add(rule: str, verdict: str, address: str, why: str) -> None:
        found.append({"rule": rule, "verdict": verdict, "address": address, "why": why})

    changing = 0
    for resource in plan.get("resource_changes") or []:
        if resource.get("mode") == "data":
            continue
        change, rtype, address = resource["change"], resource["type"], resource["address"]
        actions = set(change["actions"])
        changing += not actions <= {"no-op", "read"}
        if "delete" in actions:
            what = "replaces" if "create" in actions else "deletes"
            if rtype in STATEFUL:
                add("stateful-destroy", "block", address, f"{what} a resource that holds data")
            if rtype in EDGE:
                add("edge-destroy", "block", address, f"{what} what every user goes through")
        if "forget" in actions and rtype in STATEFUL | EDGE:
            add("forgotten", "warn", address, "stops being managed, and keeps running")
        if actions & {"create", "update"}:
            after, unknown = change.get("after") or {}, change.get("after_unknown") or {}
            opened = ingress(rtype, after, unknown)
            if opened == "open":
                add("open-ingress", "block", address, "opens a port other than 80 or 443 to the world")
            elif opened == "unknown":
                add("unreadable-ingress", "warn", address, "who may reach it is known only after apply")
            if broad := broad_iam(rtype, after):
                add("iam-wildcard", "warn", address, broad)
    if changing > LARGE_CHANGE:
        add("large-change", "warn", stack, f"{changing} resources change, more than anyone reads closely")
    return found


def one_sided(changes: dict[str, bool]) -> list[dict]:
    """cloud to "its plan changes something", for the stacks of one pull request."""
    sides = sorted(cloud for cloud, changed in changes.items() if changed and cloud in ("aws", "gcp"))
    if len(sides) != 1:
        return []
    return [{"rule": "one-sided-change", "verdict": "warn", "address": sides[0],
             "why": "only this cloud's plan changes anything: a parity divergence unless an exception explains it"}]


def verdict(findings: list[dict]) -> str:
    verdicts = {f["verdict"] for f in findings}
    return "block" if "block" in verdicts else "warn" if "warn" in verdicts else "pass"
