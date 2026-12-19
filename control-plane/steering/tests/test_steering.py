"""Run from control-plane/steering: python -m unittest discover -s tests (needs numpy)."""
import json
import os
import pathlib
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

import numpy as np

from steering import __main__ as job
from steering.recommender import CellModel, Refused, fit_p95, recommend
from steering.weekly import decide, pr_body, proposed_weights

NOW = datetime(2026, 12, 21, 4, 30, tzinfo=timezone.utc)
WEIGHTS = {"aws": 70, "gcp": 30}


def cell(name="aws", marginal=0.0003, capacity=1000.0, p95=lambda share: 100.0, se=1e-6, seen=0.75, distinct=3):
    return CellModel(name, 900.0, marginal, capacity, p95, se, seen, distinct)


def inputs(days=28, aws_per_req=0.0003, gcp_per_req=0.0002, **changes):
    rng = np.random.default_rng(3)
    rows = []
    for back in range(days, 0, -1):
        total = 2_000_000 * (1 + 0.25 * np.sin(2 * np.pi * back / 7))
        share = 0.70 + 0.05 * np.sin(back / 3)
        rows.append({"day": str(date(2026, 12, 20) - timedelta(days=back - 1)),
                     "aws": {"requests": total * share, "cost": (900 + aws_per_req * total * share) * (1 + rng.normal(0, 0.01)), "p95_ms": 120.0},
                     "gcp": {"requests": total * (1 - share), "cost": (600 + gcp_per_req * total * (1 - share)) * (1 + rng.normal(0, 0.01)), "p95_ms": 130.0}})
    return {"applied_weights": dict(WEIGHTS), "last_direction": 0, "billing_as_of": "2026-12-20", "currency": "INR", "unconverted": [],
            "capacity": {c: {"capacity_rps": 200.0, "peak_rps_7d": 60.0} for c in ("aws", "gcp")}, "days": rows, **changes}


class Policy(unittest.TestCase):
    def test_moves_towards_the_cheaper_cell_by_at_most_a_step(self):
        rec = recommend(cell(), cell("gcp", 0.0002, seen=0.35), 2e6, 60, 0.70)
        self.assertEqual((rec.w_aws, rec.binding), (0.55, "outside observed range"))
        self.assertAlmostEqual(rec.saving_month, 2e6 * 0.15 * 0.0001 * 30, places=2)

    def test_a_thin_latency_fit_halves_the_step(self):
        rec = recommend(cell(distinct=2), cell("gcp", 0.0002, seen=0.9), 2e6, 60, 0.70)
        self.assertEqual((rec.w_aws, rec.binding), (0.60, "max weekly step"))

    def test_never_moves_users_back_into_a_drained_cell(self):
        for drained in (0.0, 1.0):
            with self.assertRaisesRegex(Refused, "drained"):
                recommend(cell(), cell("gcp", 0.0002), 2e6, 60, drained)

    def test_an_unsafe_split_is_left_even_when_the_way_out_is_longer_than_a_step(self):
        # 70% of 60 RPS is 42; AWS carries 30 / 1.2 = 25, so only 41% or less is safe, 29 points away.
        rec = recommend(cell(marginal=0.0001, capacity=30), cell("gcp", 0.0009, seen=0.9), 2e6, 60, 0.70)
        self.assertEqual((rec.w_aws, rec.binding), (0.41, "safety: capacity headroom"))

    def test_an_unsafe_split_with_no_way_out_says_so(self):
        rec = recommend(cell(capacity=10), cell("gcp", capacity=10), 2e6, 60, 0.70)
        self.assertEqual((rec.w_aws, rec.binding), (0.70, "infeasible"))

    def test_a_difference_within_the_noise_changes_nothing(self):
        rec = recommend(cell(se=5e-5), cell("gcp", 0.0002, se=5e-5), 2e6, 60, 0.70)
        self.assertEqual((rec.w_aws, rec.binding), (0.70, "not significant"))

    def test_reversing_the_last_change_needs_twice_the_saving(self):
        aws, gcp = cell(marginal=0.000225), cell("gcp", 0.0002, seen=0.9)
        once = recommend(aws, gcp, 2e6, 60, 0.70, min_saving_month=150, last_direction=-1)
        back = recommend(aws, gcp, 2e6, 60, 0.70, min_saving_month=150, last_direction=1)
        self.assertEqual((once.w_aws, back.w_aws, back.binding), (0.50, 0.70, "hysteresis"))

    def test_two_days_at_nearly_the_same_share_make_no_slope(self):
        # 41 ms more at 0.2 points more share, taken as a slope, would forbid any move at all.
        predict = fit_p95(np.array([0.300, 0.302]), np.array([120.0, 161.0]))
        self.assertAlmostEqual(predict(0.40), 140.5)


class Weekly(unittest.TestCase):
    def refuses(self, text, reviewed=None, **changes):
        with self.assertRaisesRegex(Refused, text):
            decide(inputs(**changes), reviewed or WEIGHTS, NOW)

    def test_a_clear_difference_is_proposed_with_its_numbers(self):
        rec, model = decide(inputs(), WEIGHTS, NOW)
        new = proposed_weights(rec)
        self.assertLess(new["aws"], 70)
        self.assertEqual(sum(new.values()), 100)
        self.assertAlmostEqual(model["aws"]["marginal_per_1k"], 0.30, delta=0.03)
        body = pr_body(rec, WEIGHTS, model, {"scenarios": 6, "violations": 0, "reversals": 0}, "2026-12-20")
        self.assertIn(f"aws 70 to {new['aws']}", body)
        self.assertIn("INR a month", body)

    def test_refuses_stale_billing(self):
        self.refuses("96 h|99 h|100 h", billing_as_of="2026-12-16")

    def test_a_bill_three_days_after_its_day_ended_is_still_fresh(self):
        decide(inputs(billing_as_of="2026-12-18"), WEIGHTS, NOW)

    def test_refuses_without_a_bill(self):
        self.refuses("no billing data", billing_as_of=None)

    def test_refuses_too_little_history(self):
        self.refuses("20 days", days=20)

    def test_a_day_with_only_one_cells_bill_does_not_count(self):
        data = inputs(days=21)
        data["days"][3]["gcp"]["cost"] = None
        with self.assertRaisesRegex(Refused, "20 days"):
            decide(data, WEIGHTS, NOW)

    def test_refuses_while_an_evacuation_has_moved_the_weights(self):
        self.refuses("in flight", applied_weights={"aws": 0, "gcp": 100})

    def test_refuses_currencies_it_cannot_compare(self):
        self.refuses("USD", unconverted=["USD"])

    def test_refuses_unmeasured_capacity(self):
        self.refuses("never measured", capacity={"aws": {"error": "its capacity was never measured"}, "gcp": {"capacity_rps": 1, "peak_rps_7d": 1}})


class Job(unittest.TestCase):
    def propose(self, answer):
        work = pathlib.Path(tempfile.mkdtemp())
        weights, backtest = work / "w.json", work / "b.json"
        weights.write_text(json.dumps({"zone_id": "z", "weights": WEIGHTS}), encoding="utf-8")
        backtest.write_text('{"summary": {"scenarios": 6, "violations": 0, "reversals": 0}}', encoding="utf-8")
        with mock.patch.object(job, "call", return_value=answer), mock.patch.object(job, "decide", lambda i, c: decide(i, c, NOW)):
            rc = job.propose(SimpleNamespace(weights=weights, backtest=backtest, out=work / "out"))
        return rc, json.loads(weights.read_text(encoding="utf-8")), work / "out"

    def test_a_move_writes_the_weights_and_keeps_the_rest_of_the_file(self):
        rc, document, out = self.propose(inputs())
        self.assertEqual((rc, document["zone_id"]), (0, "z"))
        self.assertLess(document["weights"]["aws"], 70)
        self.assertTrue((out / "body.md").exists())

    def test_no_change_is_a_decision_and_leaves_the_file_alone(self):
        rc, document, out = self.propose(inputs(gcp_per_req=0.0003))
        self.assertEqual((rc, document["weights"]), (0, WEIGHTS))
        self.assertTrue((out / "decision.json").exists())
        self.assertFalse((out / "body.md").exists())

    def test_a_refusal_exits_3_and_decides_nothing(self):
        rc, document, out = self.propose(inputs(billing_as_of=None))
        self.assertEqual((rc, document["weights"]), (3, WEIGHTS))
        self.assertFalse((out / "decision.json").exists())

    def test_access_headers_are_sent_when_set(self):
        seen = {}

        def fake(request, timeout):
            seen.update(request.headers)
            raise OSError
        with mock.patch.dict(os.environ, {"CB_CP_URL": "http://cp", "CB_CP_TOKEN": "t", "CB_CP_ACCESS_ID": "i", "CB_CP_ACCESS_SECRET": "s"}), \
                mock.patch("urllib.request.urlopen", fake), self.assertRaises(OSError):
            job.call("/x")
        self.assertEqual((seen["Cf-access-client-id"], seen["Authorization"]), ("i", "Bearer t"))


if __name__ == "__main__":
    unittest.main()
