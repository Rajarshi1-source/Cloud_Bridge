"""The control plane's API. Off the request path: if it dies users are still served.

Cloudflare Access at the edge and this bearer token here. It refuses to start without a token, because an
API that came up open would let anyone rewrite the audit trail.
"""
from __future__ import annotations

import hmac
import json
import os
import pathlib
import re
import uuid
from datetime import date, datetime, timezone
from typing import Any, Literal

import httpx
import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response
from pydantic import BaseModel, Field

from . import capacity as cap
from . import drills as drill_math
from . import queries

TOKEN = os.environ.get("CB_CP_TOKEN")
if not TOKEN:
    raise RuntimeError("CB_CP_TOKEN is not set: refusing to start an API with no authentication")

REPO = pathlib.Path(os.environ.get("CB_REPO_DIR", "/repo"))
PROM = os.environ.get("CB_PROM_URL", "http://prometheus:9090")
DEFAULT_ENV = os.environ.get("CB_ENV", "prod")
CELL_RE = re.compile(r"^cb-(aws|gcp)-[a-z0-9-]+$")  # goes into a path and a PromQL selector
# The twin's own k6 runs would otherwise stand as its peak for a week: it shortens this. Nothing else should.
PEAK_WINDOW = os.environ.get("CB_CAPACITY_PEAK_WINDOW", "7d")
if not re.fullmatch(r"\d+[hd]", PEAK_WINDOW):
    raise RuntimeError("CB_CAPACITY_PEAK_WINDOW must look like 7d or 6h")

app = FastAPI(title="CloudBridge control plane")


class PrometheusDown(Exception):
    pass


def auth(authorization: str = Header(default="")) -> None:
    if not hmac.compare_digest(authorization.encode(), f"Bearer {TOKEN}".encode()):
        raise HTTPException(401, "a valid bearer token is required")


def db():
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        yield conn


def prom(expr: str) -> list[dict]:
    try:
        answer = httpx.get(f"{PROM}/api/v1/query", params={"query": expr}, timeout=10)
        answer.raise_for_status()
    except httpx.HTTPError as error:
        raise PrometheusDown(str(error)) from error
    return answer.json()["data"]["result"]


def now() -> datetime:
    return datetime.now(timezone.utc)


def env_of(conn, cell: str) -> str:
    row = conn.execute("SELECT env FROM cells WHERE id = %s", (cell,)).fetchone() if CELL_RE.fullmatch(cell) else None
    if row is None:
        raise HTTPException(404, f"unknown cell {cell!r}")
    return row[0]


# ---------- capacity ----------
def capacity_of(conn, cell: str) -> tuple[dict, dict]:
    env = env_of(conn, cell)
    try:
        measured = cap.measured(REPO, cell)
        current = {}
        for service in cap.SERVICES:
            running = prom(f'count(up{{job="apps",service="{service}",cb_cell="{cell}"}} == 1)')
            if running:
                current[service] = int(float(running[0]["value"][1]))
        peak = prom(f'max_over_time(sum(cb:requests:rate5m{{service="api-gateway",cb_env="{env}"}})[{PEAK_WINDOW}:5m])')
        peak_rps = float(peak[0]["value"][1]) if peak else None
        maxima = {service: cap.hpa_max(REPO, cell, service) for service in cap.SERVICES}
        return cap.summary(cell, measured, cap.per_service(measured, maxima, current), peak_rps), measured
    except cap.NotMeasured as refused:
        raise HTTPException(409, str(refused)) from refused
    except PrometheusDown as down:
        raise HTTPException(503, f"Prometheus unreachable, refusing to guess: {down}") from down


@app.get("/capacity/{cell}", dependencies=[Depends(auth)])
def capacity_route(cell: str, conn=Depends(db)) -> dict[str, Any]:
    return {**capacity_of(conn, cell)[0], "as_of": now()}


@app.get("/capacity/{cell}/evacuation-plan", dependencies=[Depends(auth)])
def evacuation_plan(cell: str, headroom: float = 1.2, conn=Depends(db)) -> dict[str, Any]:
    if headroom < 1:
        raise HTTPException(422, "headroom below 1 plans for less than the peak")
    return cap.evacuation_plan(capacity_of(conn, cell)[0], headroom)


@app.get("/capacity/{cell}/chart-replicas", dependencies=[Depends(auth)])
def chart_replicas(cell: str, conn=Depends(db)) -> dict[str, Any]:
    """What failback resets pre-warmed HPAs to: Git's numbers, so a failback needs no traffic history."""
    env_of(conn, cell)
    try:
        return {"services": [{"service": s, "min_replicas": cap.hpa_min(REPO, cell, s)} for s in cap.SERVICES]}
    except cap.NotMeasured as refused:
        raise HTTPException(409, str(refused)) from refused


@app.get("/evacuation-proposal", dependencies=[Depends(auth)])
def evacuation_proposal(from_cell: str = Query(alias="from"), to_cell: str = Query(alias="to"), conn=Depends(db)) -> dict[str, Any]:
    """What a human approves on the prod path: never acts. An unmeasured target is a 409, not a proposal."""
    if env_of(conn, from_cell) != env_of(conn, to_cell) or from_cell == to_cell:
        raise HTTPException(422, "a proposal moves traffic between two different cells of one environment")
    summary = capacity_of(conn, to_cell)[0]
    return {"from": from_cell, "to": to_cell, "as_of": now(),
            "proposed_weights": {drill_math.cloud_of(from_cell): 0, drill_math.cloud_of(to_cell): 100},
            "capacity_ratio": summary["capacity_ratio"],
            "capacity_ratio_at_current_replicas": summary["capacity_ratio_at_current_replicas"]}


# ---------- drills ----------
class DrillIn(BaseModel):
    from_cell: str
    to_cell: str
    mode: Literal["drill", "real"]


class StepIn(BaseModel):
    seq: int = Field(ge=0)
    weights: dict[str, int]
    burn_rate: float | None = None
    p95_ms: float | None = None
    decision: Literal["advance", "hold", "abort"]


class DrillPatch(BaseModel):
    outcome: Literal["aborted", "rolled_back", "completed"] | None = None
    capacity_ratio: float | None = None
    capacity_ratio_after_prewarm: float | None = None
    prewarm_seconds: int | None = Field(default=None, ge=0)
    failback_seconds: int | None = Field(default=None, ge=0)
    shift_started: bool = False


def configured_weights() -> dict[str, int]:
    return json.loads((REPO / "infra/live/global/30-traffic/terraform.tfvars.json").read_text(encoding="utf-8"))["weights"]


def drill_exists(conn, drill_id: uuid.UUID) -> None:
    if conn.execute("SELECT 1 FROM drills WHERE id = %s", (drill_id,)).fetchone() is None:
        raise HTTPException(404, "no such drill")


@app.post("/drills", status_code=201, dependencies=[Depends(auth)])
def open_drill(drill: DrillIn, conn=Depends(db)) -> dict[str, str]:
    env = env_of(conn, drill.from_cell)
    if env_of(conn, drill.to_cell) != env or drill.from_cell == drill.to_cell:
        raise HTTPException(422, "a drill moves traffic between two different cells of one environment")
    row = conn.execute("""INSERT INTO drills (env, from_cell, to_cell, mode, original_weights)
                          VALUES (%s, %s, %s, %s, %s::jsonb) RETURNING id""",
                       (env, drill.from_cell, drill.to_cell, drill.mode, json.dumps(configured_weights()))).fetchone()
    return {"id": str(row[0])}


@app.post("/drills/{drill_id}/steps", status_code=201, dependencies=[Depends(auth)])
def add_step(drill_id: uuid.UUID, step: StepIn, conn=Depends(db)) -> dict[str, str]:
    drill_exists(conn, drill_id)
    conn.execute("""INSERT INTO drill_steps (drill_id, seq, weights, burn_rate, p95_ms, decision)
                    VALUES (%s, %s, %s::jsonb, %s, %s, %s)
                    ON CONFLICT (drill_id, seq) DO UPDATE SET weights = EXCLUDED.weights, burn_rate = EXCLUDED.burn_rate,
                      p95_ms = EXCLUDED.p95_ms, decision = EXCLUDED.decision""",
                 (drill_id, step.seq, json.dumps(step.weights), step.burn_rate, step.p95_ms, step.decision))
    return {"status": "recorded"}


def gateway_counts(env: str, started: datetime | None) -> tuple[int | None, int | None]:
    """Gateway requests and 5xx since the shift began. No requests series at all is unknown, never 0 errors;
    with requests, no 5xx series does mean 0, because the series only exists once one has happened."""
    if started is None:
        return None, None
    window = max(60, int((now() - started).total_seconds()))
    selector = f'service="api-gateway",cb_env="{env}",uri!~"/actuator.*|/healthz.*|/admin.*"'
    try:
        total = prom(f"sum(increase(http_server_requests_seconds_count{{{selector}}}[{window}s]))")
        errors = prom(f'sum(increase(http_server_requests_seconds_count{{{selector},status=~"5.."}}[{window}s]))')
    except PrometheusDown:
        return None, None
    if not total:
        return None, None
    return round(float(total[0]["value"][1])), round(float(errors[0]["value"][1])) if errors else 0


def finish_drill(conn, drill_id: uuid.UUID, outcome: str) -> dict[str, Any]:
    env, started = conn.execute("SELECT env, shift_started_at FROM drills WHERE id = %s", (drill_id,)).fetchone()
    steps = queries.rows(conn, "SELECT seq, at, burn_rate::float AS burn_rate, decision FROM drill_steps WHERE drill_id = %s ORDER BY seq", drill_id)
    shift = drill_math.shift_seconds(started, steps)
    burns = [s["burn_rate"] for s in steps if s["burn_rate"] is not None]
    requests, errors = gateway_counts(env, started)
    conn.execute("""UPDATE drills SET outcome = %s, finished_at = now(), shift_seconds = %s, burn_rate_max = %s,
                      requests_during = %s, errors_during = %s WHERE id = %s""",
                 (outcome, shift, max(burns) if burns else None, requests, errors, drill_id))
    return {"id": str(drill_id), "outcome": outcome, "shift_seconds": shift, "burn_rate_max": max(burns) if burns else None,
            "requests_during": requests, "errors_during": errors}


@app.patch("/drills/{drill_id}", dependencies=[Depends(auth)])
def patch_drill(drill_id: uuid.UUID, patch: DrillPatch, conn=Depends(db)) -> dict[str, Any]:
    drill_exists(conn, drill_id)
    conn.execute("""UPDATE drills SET capacity_ratio = COALESCE(%s, capacity_ratio),
                      capacity_ratio_after_prewarm = COALESCE(%s, capacity_ratio_after_prewarm),
                      prewarm_seconds = COALESCE(%s, prewarm_seconds), failback_seconds = COALESCE(%s, failback_seconds),
                      shift_started_at = CASE WHEN %s THEN COALESCE(shift_started_at, now()) ELSE shift_started_at END
                    WHERE id = %s""",
                 (patch.capacity_ratio, patch.capacity_ratio_after_prewarm, patch.prewarm_seconds, patch.failback_seconds,
                  patch.shift_started, drill_id))
    return finish_drill(conn, drill_id, patch.outcome) if patch.outcome else {"status": "ok"}


@app.post("/drills/{drill_id}/complete", dependencies=[Depends(auth)])
def complete_drill(drill_id: uuid.UUID, conn=Depends(db)) -> dict[str, Any]:
    drill_exists(conn, drill_id)
    return finish_drill(conn, drill_id, "completed")


@app.get("/drills/{drill_id}/original-weights", dependencies=[Depends(auth)])
def original_weights(drill_id: uuid.UUID, conn=Depends(db)) -> dict[str, Any]:
    row = conn.execute("SELECT original_weights, from_cell, to_cell FROM drills WHERE id = %s", (drill_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "no such drill")
    return {"weights": row[0], "halfway": drill_math.halfway(row[0], row[1], row[2])}


def drill_detail(conn, drill_id: uuid.UUID | None) -> tuple[dict, list[dict]]:
    found = queries.rows(conn, "SELECT * FROM drills WHERE id = %s", drill_id) if drill_id else \
        queries.rows(conn, "SELECT * FROM drills WHERE outcome <> 'running' ORDER BY started_at DESC LIMIT 1")
    if not found:
        raise HTTPException(404, "no such drill")
    return found[0], queries.rows(conn, "SELECT seq, weights, burn_rate, p95_ms, decision, at FROM drill_steps WHERE drill_id = %s ORDER BY seq", found[0]["id"])


@app.get("/drills", dependencies=[Depends(auth)])
def list_drills(env: str = DEFAULT_ENV, conn=Depends(db)) -> dict[str, Any]:
    return {"as_of": now(), "env": env, "drills": queries.rows(conn, """
        SELECT id, from_cell, to_cell, mode, outcome, capacity_ratio::float AS capacity_ratio, shift_seconds, failback_seconds,
               burn_rate_max::float AS burn_rate_max, requests_during, errors_during, started_at, finished_at
        FROM drills WHERE env = %s ORDER BY started_at DESC LIMIT 50""", env)}


@app.get("/drills/latest/report.md", dependencies=[Depends(auth)])
def latest_report(conn=Depends(db)) -> Response:
    return Response(drill_math.report(*drill_detail(conn, None)), media_type="text/markdown; charset=utf-8")


@app.get("/drills/{drill_id}/report.md", dependencies=[Depends(auth)])
def drill_report(drill_id: uuid.UUID, conn=Depends(db)) -> Response:
    return Response(drill_math.report(*drill_detail(conn, drill_id)), media_type="text/markdown; charset=utf-8")


@app.get("/drills/{drill_id}", dependencies=[Depends(auth)])
def get_drill(drill_id: uuid.UUID, conn=Depends(db)) -> dict[str, Any]:
    drill, steps = drill_detail(conn, drill_id)
    numeric = ("capacity_ratio", "capacity_ratio_after_prewarm", "burn_rate_max")
    return {"as_of": now(), "drill": {**drill, **{k: None if drill[k] is None else float(drill[k]) for k in numeric}},
            "steps": [{**s, "burn_rate": None if s["burn_rate"] is None else float(s["burn_rate"]),
                       "p95_ms": None if s["p95_ms"] is None else float(s["p95_ms"])} for s in steps]}


# ---------- traffic changes ----------
class TrafficIn(BaseModel):
    weights: dict[str, int]
    source: Literal["manual", "recommender", "evacuation", "failback", "drill", "break_glass"]
    pr_url: str | None = None
    drill_id: uuid.UUID | None = None


@app.post("/traffic-changes", status_code=201, dependencies=[Depends(auth)])
def traffic_change(change: TrafficIn, conn=Depends(db)) -> dict[str, str]:
    try:
        row = conn.execute("INSERT INTO traffic_changes (weights, source, pr_url, drill_id) VALUES (%s::jsonb, %s, %s, %s) RETURNING id",
                           (json.dumps(change.weights), change.source, change.pr_url, change.drill_id)).fetchone()
        if change.source == "recommender":
            conn.execute("UPDATE steering_recommendations SET decided = 'merged' WHERE pr_url = %s AND decided = 'pending'", (change.pr_url,))
    except psycopg.errors.RaiseException as refused:  # the trigger enforces sum = 100 and the warm floor
        raise HTTPException(422, str(refused).splitlines()[0]) from refused
    return {"id": str(row[0])}


@app.get("/traffic-changes", dependencies=[Depends(auth)])
def traffic_changes(limit: int = Query(default=50, ge=1, le=500), conn=Depends(db)) -> dict[str, Any]:
    return {"as_of": now(), "changes": queries.rows(conn, """SELECT id, weights, source, pr_url, drill_id, applied_at
                                                             FROM traffic_changes ORDER BY applied_at DESC LIMIT %s""", limit)}


# ---------- parity ----------
class FindingIn(BaseModel):
    check_id: str
    weight: float = Field(gt=0)
    values: dict[str, Any]
    status: Literal["match", "diverged", "excepted", "unknown"]
    note: str | None = None
    exception_expires: date | None = None


class SnapshotIn(BaseModel):
    env: str
    score: float = Field(ge=0, le=1)
    passed: bool
    trigger: Literal["pr", "post_sync", "nightly", "manual"]
    commit_sha: str | None = None
    findings: list[FindingIn] = Field(min_length=1)


@app.post("/parity/snapshots", status_code=201, dependencies=[Depends(auth)])
def store_snapshot(snapshot: SnapshotIn, conn=Depends(db)) -> dict[str, str]:
    if snapshot.passed and snapshot.score < 1:
        raise HTTPException(422, "a snapshot below 1.0 can't have passed")
    with conn.transaction():
        row = conn.execute("""INSERT INTO parity_snapshots (env, score, passed, trigger, commit_sha)
                              VALUES (%s, %s, %s, %s, %s) RETURNING id""",
                           (snapshot.env, snapshot.score, snapshot.passed, snapshot.trigger, snapshot.commit_sha)).fetchone()
        with conn.cursor() as cursor:
            cursor.executemany("""INSERT INTO parity_findings (snapshot_id, check_id, weight, cell_values, status, note, exception_expires)
                                  VALUES (%s, %s, %s, %s::jsonb, %s, %s, %s)""",
                               [(row[0], f.check_id, f.weight, json.dumps(f.values), f.status, f.note, f.exception_expires)
                                for f in snapshot.findings])
    return {"id": str(row[0])}


@app.get("/parity", dependencies=[Depends(auth)])
def parity(env: str = DEFAULT_ENV, conn=Depends(db)) -> dict[str, Any]:
    return {**queries.parity(conn, env), "as_of": now()}


# ---------- steering ----------
class RecommendationIn(BaseModel):
    current_weights: dict[str, int]
    proposed: dict[str, int]
    est_saving_inr_month: float
    binding_constraint: str
    model: dict[str, Any]
    backtest: dict[str, Any]
    data_as_of: datetime
    pr_url: str | None = None


@app.get("/steering/inputs", dependencies=[Depends(auth)])
def steering_inputs(env: str = DEFAULT_ENV, conn=Depends(db)) -> dict[str, Any]:
    """Everything the weekly recommender needs. It decides nothing: that happens in the workflow, in reviewed code."""
    clouds = {r["id"]: r["cloud"] for r in queries.rows(conn, "SELECT id, cloud::text AS cloud FROM cells WHERE env = %s ORDER BY id", env)}
    if sorted(clouds.values()) != ["aws", "gcp"]:
        raise HTTPException(409, f"environment {env!r} needs exactly one cell on each cloud")
    applied = conn.execute("SELECT weights FROM traffic_changes ORDER BY applied_at DESC LIMIT 1").fetchone()
    direction = conn.execute(queries.LAST_DIRECTION).fetchone()
    capacity = {}
    for cell, cloud in clouds.items():
        try:
            summary = capacity_of(conn, cell)[0]
            capacity[cloud] = {k: summary[k] for k in ("capacity_rps", "peak_rps_7d")}
        except HTTPException as refused:
            capacity[cloud] = {"error": refused.detail}
    return {"as_of": now(), "env": env, "currency": "INR", "applied_weights": applied[0] if applied else None,
            "last_direction": direction[0] if direction else 0, "capacity": capacity,
            **queries.steering_days(queries.rows(conn, queries.STEERING_DAYS, list(clouds)), clouds)}


@app.post("/steering/recommendations", status_code=201, dependencies=[Depends(auth)])
def store_recommendation(rec: RecommendationIn, conn=Depends(db)) -> dict[str, str]:
    moved = rec.proposed != rec.current_weights
    if moved and not rec.pr_url:
        raise HTTPException(422, "a proposed change needs its pull request")
    with conn.transaction():
        conn.execute("UPDATE steering_recommendations SET decided = 'closed' WHERE decided = 'pending'")  # this run replaces it
        row = conn.execute("""INSERT INTO steering_recommendations (current_weights, proposed, est_saving_inr_month, binding_constraint,
                                model, backtest, data_as_of, pr_url, decided)
                              VALUES (%s::jsonb, %s::jsonb, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s) RETURNING id""",
                           (json.dumps(rec.current_weights), json.dumps(rec.proposed), rec.est_saving_inr_month, rec.binding_constraint,
                            json.dumps(rec.model), json.dumps(rec.backtest), rec.data_as_of, rec.pr_url if moved else None,
                            "pending" if moved else "no_change")).fetchone()
    return {"id": str(row[0])}


@app.get("/steering/recommendations", dependencies=[Depends(auth)])
def recommendations(conn=Depends(db)) -> dict[str, Any]:
    return {"as_of": now(), "recommendations": queries.rows(conn, """
        SELECT id, current_weights, proposed, est_saving_inr_month::float AS est_saving_inr_month, binding_constraint, model, backtest,
               data_as_of, pr_url, decided, created_at FROM steering_recommendations ORDER BY created_at DESC LIMIT 20""")}


# ---------- plan risk ----------
class PlanRiskIn(BaseModel):
    pr_number: int = Field(gt=0)
    stack: str
    plan_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    verdict: Literal["pass", "warn", "block"]
    overridden: bool = False
    approver: str | None = None
    findings: list[dict[str, Any]]


@app.post("/plan-risk/reports", status_code=201, dependencies=[Depends(auth)])
def store_plan_risk(report: PlanRiskIn, conn=Depends(db)) -> dict[str, str]:
    if report.overridden and not (report.approver and report.verdict == "block"):
        raise HTTPException(422, "only a block can be overridden, and only by someone with a name")
    row = conn.execute("""INSERT INTO plan_risk_reports (pr_number, stack, plan_sha256, verdict, overridden, approver, findings)
                          VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)
                          ON CONFLICT (pr_number, stack, plan_sha256) DO UPDATE SET verdict = EXCLUDED.verdict,
                            overridden = EXCLUDED.overridden, approver = EXCLUDED.approver, findings = EXCLUDED.findings RETURNING id""",
                       (report.pr_number, report.stack, report.plan_sha256, report.verdict, report.overridden,
                        report.approver if report.overridden else None, json.dumps(report.findings))).fetchone()
    return {"id": str(row[0])}


@app.get("/plan-risk/reports", dependencies=[Depends(auth)])
def plan_risk_reports(conn=Depends(db)) -> dict[str, Any]:
    return {"as_of": now(), "reports": queries.rows(conn, """SELECT id, pr_number, stack, plan_sha256, verdict, overridden, approver,
        findings, created_at FROM plan_risk_reports ORDER BY created_at DESC LIMIT 50""")}


# ---------- what the dashboard reads ----------
@app.get("/overview", dependencies=[Depends(auth)])
def overview(env: str = DEFAULT_ENV, conn=Depends(db)) -> dict[str, Any]:
    cells = queries.rows(conn, "SELECT id AS cell, cloud::text AS cloud FROM cells WHERE env = %s ORDER BY id", env)
    latest = queries.rows(conn, "SELECT weights, source, applied_at FROM traffic_changes ORDER BY applied_at DESC LIMIT 1")
    availability, latency, observed, reachable = {}, {}, None, True
    try:
        availability = {r["metric"]["cb_cell"]: float(r["value"][1]) for r in prom(f'cb:availability:ratio_rate1h{{cb_env="{env}"}}')}
        latency = {r["metric"]["cb_cell"]: float(r["value"][1]) for r in prom(f'cb:latency_p95:5m{{service="api-gateway",cb_env="{env}"}}')}
        # cb:split:observed, within one environment: the receiver may hold several.
        users = f'http_server_requests_seconds_count{{service="api-gateway",cb_env="{env}",uri!~"/actuator.*|/healthz.*|/admin.*"}}'
        split = {r["metric"]["cb_cell"]: float(r["value"][1]) for r in prom(
            f"sum by (cb_cell) (rate({users}[5m])) / ignoring (cb_cell) group_left () (sum (rate({users}[5m])) > 0)")}
        shares = {c["cloud"]: split[c["cell"]] * 100 for c in cells if c["cell"] in split}
        if shares:  # a cell with traffic and one without is a measured 100/0
            observed = {c["cloud"]: shares.get(c["cloud"], 0.0) for c in cells}
    except PrometheusDown:
        reachable = False
    latency = {cell: None if value != value else value * 1000 for cell, value in latency.items()}  # NaN: no requests
    availability = {cell: None if value != value else value for cell, value in availability.items()}
    drills = queries.rows(conn, """SELECT id, from_cell, to_cell, outcome, shift_seconds, finished_at FROM drills
                                   WHERE env = %s AND outcome <> 'running' ORDER BY finished_at DESC LIMIT 1""", env)
    return {
        "as_of": now(), "env": env, "prometheus_reachable": reachable,
        "configured": latest[0] if latest else None,
        "observed": observed,
        "cells": [{**c, "availability": availability.get(c["cell"]), "p95_ms": latency.get(c["cell"])} for c in cells],
        "parity": queries.latest_parity(conn, env),
        "last_drill": drills[0] if drills else None,
    }


@app.get("/cost", dependencies=[Depends(auth)])
def cost(conn=Depends(db)) -> dict[str, Any]:
    return {**queries.cost(conn), "as_of": now(), "window_days": 30}


# ---------- unauthenticated ----------
@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/metrics")
def metrics(conn=Depends(db)) -> Response:
    """Timestamps only, and only when the thing happened: the staleness alerts rely on absent()."""
    lines = []
    for name, sql in (("cb_billing_latest_timestamp", queries.BILLING_LATEST), ("cb_last_drill_success_timestamp", queries.LAST_DRILL)):
        row = conn.execute(sql).fetchone()
        if row and row[0] is not None:
            lines += [f"# TYPE {name} gauge", f"{name} {row[0]}"]
    return Response("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")
