"""The capacity arithmetic and the routes' refusals, with no database or Prometheus. The SQL runs against
real Postgres in tools/dev/twin/cost.sh and twin.sh parity."""
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
os.environ["CB_CP_TOKEN"] = "test-token"
os.environ.setdefault("DATABASE_URL", "postgresql://unused")

from fastapi.testclient import TestClient  # noqa: E402

from cpapi import capacity as cap  # noqa: E402
from cpapi import drills  # noqa: E402
from cpapi import main  # noqa: E402
from cpapi import queries  # noqa: E402

HEADERS = {"Authorization": "Bearer test-token"}
MEASURED = {"perPodRps": {"api-gateway": 40, "order-service": 8, "inventory-service": 48},
            "fanout": {"order-service": 0.2, "inventory-service": 1.2}, "measuredAt": "2026-11-03T00:00:00Z"}
MAXIMA = {"api-gateway": 6, "order-service": 4, "inventory-service": 2}


class Capacity(unittest.TestCase):
    def rows(self, current=None):
        return cap.per_service(MEASURED, MAXIMA, current or {})

    def test_it_divides_by_fanout_and_takes_the_lowest(self):
        rows = {r["service"]: r["capacity_rps"] for r in self.rows()}
        self.assertEqual(rows, {"api-gateway": 240, "order-service": 160, "inventory-service": 80})
        result = cap.summary("c", MEASURED, self.rows(), 40.0)
        self.assertEqual(result["capacity_rps"], 80)
        self.assertEqual(result["capacity_ratio"], 2)

    def test_unknown_current_replicas_is_no_ratio_rather_than_zero(self):
        self.assertIsNone(cap.summary("c", MEASURED, self.rows(), 40.0)["capacity_ratio_at_current_replicas"])
        current = {"api-gateway": 1, "order-service": 1, "inventory-service": 1}
        self.assertEqual(cap.summary("c", MEASURED, self.rows(current), 40.0)["capacity_ratio_at_current_replicas"], 1)

    def test_an_unmeasured_service_is_refused(self):
        for broken in ({**MEASURED, "perPodRps": {**MEASURED["perPodRps"], "order-service": 0}},
                       {**MEASURED, "fanout": {"inventory-service": 1.2}},
                       {}):
            with self.assertRaises(cap.NotMeasured):
                cap.per_service(broken, MAXIMA, {})

    def test_no_traffic_history_is_refused(self):
        for peak in (None, 0.0):
            with self.assertRaises(cap.NotMeasured):
                cap.summary("c", MEASURED, self.rows(), peak)

    def test_the_plan_rounds_up_and_reports_what_hpa_max_cannot_reach(self):
        summary = cap.summary("c", MEASURED, self.rows(), 40.0)
        plan = {s["service"]: s for s in cap.evacuation_plan(summary, 1.2)["services"]}
        self.assertEqual(plan["api-gateway"]["min_replicas"], 2)        # 48 / 40 rounds up
        self.assertEqual(plan["inventory-service"]["min_replicas"], 2)  # 48 x 1.2 / 48 = 1.2
        self.assertEqual(plan["order-service"]["min_replicas"], 2)      # 48 x 0.2 / 8 = 1.2
        tight = cap.summary("c", MEASURED, self.rows(), 400.0)
        plan = {s["service"]: s for s in cap.evacuation_plan(tight, 1.2)["services"]}
        self.assertEqual((plan["inventory-service"]["min_replicas"], plan["inventory-service"]["shortfall_replicas"]), (2, 10))


class CellFiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = pathlib.Path(tmp.name)
        (self.repo / "gitops" / "cells" / "cb-aws-x").mkdir(parents=True)
        (self.repo / "gitops" / "charts" / "order-service").mkdir(parents=True)
        (self.repo / "gitops" / "cells" / "cb-aws-x" / "capacity.yaml").write_text("measuredAt: then\n")
        (self.repo / "gitops" / "cells" / "cb-aws-x" / "values.yaml").write_text("replicas: {max: 9}\n")
        (self.repo / "gitops" / "charts" / "order-service" / "values.yaml").write_text("replicas: {max: 4}\n")
        (self.repo / "gitops" / "capacity.yaml").write_text("measuredAt: outside\n")
        (self.repo / "gitops" / "values.yaml").write_text("replicas: {max: 99}\n")

    def test_a_cell_reads_its_own_files(self):
        self.assertEqual(cap.measured(self.repo, "cb-aws-x"), {"measuredAt": "then"})
        self.assertEqual(cap.hpa_max(self.repo, "cb-aws-x", "order-service"), 9)

    def test_a_name_cannot_leave_the_cells_directory(self):
        for name in ("..", "../", "cb-aws-x/../..", str(self.repo / "gitops")):
            with self.subTest(name), self.assertRaises(cap.NotMeasured):
                cap.measured(self.repo, name)
            with self.subTest(name), self.assertRaises(cap.NotMeasured):
                cap.hpa_max(self.repo, name, "order-service")


class Conn:
    """Answers env_of and nothing else."""

    def __init__(self, env="local"):
        self.env = env

    def execute(self, sql, params=None):
        return mock.Mock(fetchone=lambda: (self.env,) if self.env else None, fetchall=lambda: [])


class Routes(unittest.TestCase):
    def setUp(self):
        main.app.dependency_overrides[main.db] = lambda: Conn()
        self.addCleanup(main.app.dependency_overrides.clear)
        self.client = TestClient(main.app)

    def test_a_cell_name_with_a_trailing_newline_is_unknown(self):
        self.assertEqual(self.client.get("/capacity/cb-aws-x%0A", headers=HEADERS).status_code, 404)

    def test_every_route_but_health_needs_the_token(self):
        open_routes = {"/healthz", "/metrics"}
        for route in main.app.routes:
            path = getattr(route, "path", "")
            if path in open_routes or path.startswith(("/docs", "/redoc", "/openapi")):
                continue
            for method in route.methods - {"HEAD", "OPTIONS"}:
                url = path.replace("{cell}", "cb-aws-local").replace("{drill_id}", "00000000-0000-0000-0000-000000000000")
                self.assertEqual(self.client.request(method, url, json={}).status_code, 401, f"{method} {path}")
                wrong = self.client.request(method, url, json={}, headers={"Authorization": "Bearer nope"})
                self.assertEqual(wrong.status_code, 401, f"{method} {path}")

    def test_health_needs_no_token(self):
        self.assertEqual(self.client.get("/healthz").status_code, 200)

    def test_it_will_not_start_without_a_token(self):
        env = {k: v for k, v in os.environ.items() if k != "CB_CP_TOKEN"}
        done = subprocess.run([sys.executable, "-c", "import cpapi.main"], cwd=pathlib.Path(__file__).resolve().parents[1],
                              env=env, capture_output=True, text=True)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("CB_CP_TOKEN", done.stderr)

    def test_a_cell_name_can_not_reach_a_path_or_a_selector(self):
        for bad in ("..%2f..%2fetc", 'cb-aws-x"}', "nope"):
            self.assertEqual(self.client.get(f"/capacity/{bad}", headers=HEADERS).status_code, 404, bad)

    def test_a_snapshot_cannot_claim_a_pass_below_one(self):
        body = {"env": "local", "score": 0.9, "passed": True, "trigger": "manual",
                "findings": [{"check_id": "x", "weight": 1, "values": {}, "status": "match"}]}
        self.assertEqual(self.client.post("/parity/snapshots", json=body, headers=HEADERS).status_code, 422)

    def test_a_snapshot_needs_known_statuses_and_some_findings(self):
        body = {"env": "local", "score": 1, "passed": True, "trigger": "manual", "findings": []}
        self.assertEqual(self.client.post("/parity/snapshots", json=body, headers=HEADERS).status_code, 422)
        body["findings"] = [{"check_id": "x", "weight": 1, "values": {}, "status": "fine"}]
        self.assertEqual(self.client.post("/parity/snapshots", json=body, headers=HEADERS).status_code, 422)

    def test_capacity_refuses_when_prometheus_is_down(self):
        with mock.patch.object(main, "prom", side_effect=main.PrometheusDown("no route")), \
                mock.patch.object(cap, "measured", return_value=MEASURED):
            self.assertEqual(self.client.get("/capacity/cb-aws-local", headers=HEADERS).status_code, 503)

    def test_capacity_refuses_with_no_measurement(self):
        with mock.patch.object(cap, "measured", side_effect=cap.NotMeasured("never measured")):
            answer = self.client.get("/capacity/cb-aws-local", headers=HEADERS)
        self.assertEqual(answer.status_code, 409)
        self.assertIn("never measured", answer.text)


class Steering(unittest.TestCase):
    CLOUDS = {"cb-aws-x": "aws", "cb-gcp-x": "gcp"}

    def row(self, cell, day, cost=1.0, unconverted=None):
        return {"cell_id": cell, "day": day, "cost": cost, "unconverted": unconverted, "requests": 10, "p95_ms": 5.0}

    def test_the_older_bill_dates_the_data_and_its_newest_day_is_not_fitted(self):
        found = [self.row(c, d) for c in self.CLOUDS for d in ("2026-12-01", "2026-12-02")] + [self.row("cb-aws-x", "2026-12-03")]
        answer = queries.steering_days(found, self.CLOUDS)
        self.assertEqual(answer["billing_as_of"], "2026-12-02")
        self.assertEqual([d["day"] for d in answer["days"]], ["2026-12-01"])
        self.assertEqual(set(answer["days"][0]), {"day", "aws", "gcp"})

    def test_one_cloud_without_a_bill_is_no_date_and_no_days(self):
        answer = queries.steering_days([self.row("cb-aws-x", "2026-12-01")], self.CLOUDS)
        self.assertEqual((answer["billing_as_of"], answer["days"]), (None, []))

    def test_a_currency_with_no_rate_is_named(self):
        self.assertEqual(queries.steering_days([self.row("cb-aws-x", "2026-12-01", None, ["USD"])], self.CLOUDS)["unconverted"], ["USD"])


class Refusals(unittest.TestCase):
    def setUp(self):
        main.app.dependency_overrides[main.db] = lambda: Conn()
        self.client = TestClient(main.app)
        self.addCleanup(main.app.dependency_overrides.clear)

    def test_a_move_without_its_pull_request_is_not_stored(self):
        body = {"current_weights": {"aws": 70, "gcp": 30}, "proposed": {"aws": 60, "gcp": 40}, "est_saving_inr_month": 1,
                "binding_constraint": "none", "model": {}, "backtest": {}, "data_as_of": "2026-12-01T00:00:00Z"}
        self.assertEqual(self.client.post("/steering/recommendations", json=body, headers=HEADERS).status_code, 422)

    def test_an_override_needs_a_name_and_a_block(self):
        body = {"pr_number": 1, "stack": "s", "plan_sha256": "a" * 64, "findings": [], "overridden": True}
        for extra in ({"verdict": "block"}, {"verdict": "warn", "approver": "someone"}):
            self.assertEqual(self.client.post("/plan-risk/reports", json={**body, **extra}, headers=HEADERS).status_code, 422, extra)


class DrillArithmetic(unittest.TestCase):
    STARTED = datetime(2026, 11, 3, 12, 0, tzinfo=UTC)

    def step(self, seconds, decision="continue"):
        return {"seq": seconds, "at": self.STARTED + timedelta(seconds=seconds), "decision": decision,
                "weights": {"aws": 0, "gcp": 100}, "burn_rate": 0.0, "p95_ms": 100.0}

    def test_the_first_step_back_is_half_the_share_and_keeps_the_warm_floor(self):
        self.assertEqual(drills.halfway({"aws": 70, "gcp": 30}, "cb-aws-local", "cb-gcp-local"), {"aws": 35, "gcp": 65})
        self.assertEqual(drills.halfway({"aws": 70, "gcp": 30}, "cb-gcp-local", "cb-aws-local"), {"gcp": 15, "aws": 85})
        self.assertEqual(drills.halfway({"aws": 85, "gcp": 15}, "cb-gcp-local", "cb-aws-local"), {"gcp": 10, "aws": 90})
        self.assertEqual(drills.halfway({"aws": 100, "gcp": 0}, "cb-gcp-local", "cb-aws-local"), {"gcp": 0, "aws": 100})

    def test_shift_time_counts_from_the_first_change_and_not_the_hold(self):
        steps = [self.step(150), self.step(300), self.step(450), self.step(1050, "hold")]
        self.assertEqual(drills.shift_seconds(self.STARTED, steps), 450)

    def test_a_shift_that_never_started_is_no_number(self):
        self.assertIsNone(drills.shift_seconds(None, [self.step(150)]))
        self.assertIsNone(drills.shift_seconds(self.STARTED, []))
        self.assertIsNone(drills.shift_seconds(self.STARTED, [self.step(10, "hold")]))

    def test_a_report_never_shows_a_zero_it_did_not_measure(self):
        drill = {"id": "d1", "from_cell": "cb-aws-local", "to_cell": "cb-gcp-local", "outcome": "aborted", "mode": "drill",
                 "env": "local", "started_at": self.STARTED}
        text = drills.report(drill, [])
        self.assertIn("| Capacity ratio before the shift | not measured |", text)
        self.assertIn("| Gateway 5xx during the drill | not measured |", text)
        self.assertNotIn("| 0", text)

    def test_a_measured_zero_is_reported_as_zero(self):
        drill = {"id": "d1", "from_cell": "cb-aws-local", "to_cell": "cb-gcp-local", "outcome": "completed", "mode": "drill",
                 "env": "local", "started_at": self.STARTED, "errors_during": 0}
        self.assertIn("| Gateway 5xx during the drill | 0 |", drills.report(drill, [self.step(150)]))


if __name__ == "__main__":
    unittest.main()
