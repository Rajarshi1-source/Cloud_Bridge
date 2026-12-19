"""The override, the CLI's refusals and the explainer's silence. The rules themselves are graded in evals/plan-risk."""
import io
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import explainer  # noqa: E402
import gate  # noqa: E402

READ = "2026-12-19T10:00:00Z"


def event(kind, at, label="allow-destructive", who="someone"):
    return {"event": kind, "created_at": f"2026-12-19T{at}:00Z", "label": {"name": label}, "actor": {"login": who}}


class Override(unittest.TestCase):
    def test_a_label_after_the_plan_names_who_applied_it(self):
        self.assertEqual(gate.override([event("labeled", "10:05")], READ)["approver"], "someone")

    def test_what_does_not_count(self):
        for events, why in (([], "no label"), ([event("labeled", "09:00")], "older than the plan"),
                            ([event("labeled", "10:05"), event("unlabeled", "10:06")], "taken off again"),
                            ([event("labeled", "10:05", label="other")], "another label")):
            self.assertIsNone(gate.override(events, READ), why)
        self.assertIsNone(gate.override([event("labeled", "10:05")], ""), "no finished plan to have read")

    def test_the_last_one_to_apply_it_is_the_one_named(self):
        events = [event("labeled", "10:01", who="a"), event("unlabeled", "10:02"), event("labeled", "10:03", who="b")]
        self.assertEqual(gate.override(events, READ)["approver"], "b")


class Gate(unittest.TestCase):
    ALLOWED = {"approver": "someone", "at": "2026-12-19T10:05:00Z"}

    def run_gate(self, verdict, events=(), env=None, post=None):
        with tempfile.TemporaryDirectory() as tmp:
            report = pathlib.Path(tmp, "report-x")
            report.mkdir()
            (report / "report.json").write_text(json.dumps({"stack": "x", "status": "planned", "plan_sha256": "a" * 64}))
            if verdict:
                (report / "risk.json").write_text(json.dumps({"verdict": verdict, "findings": []}))
            pathlib.Path(tmp, "events.json").write_text(json.dumps(list(events)))
            argv = ["gate.py", tmp, "--pr", "7", "--events", f"{tmp}/events.json", "--readable-since", READ]
            with mock.patch.object(sys, "argv", argv), mock.patch.dict("os.environ", env or {"CB_CP_URL": ""}), \
                    mock.patch("urllib.request.urlopen", post or mock.MagicMock()) as opened, mock.patch("sys.stdout", io.StringIO()), \
                    mock.patch("sys.stderr", io.StringIO()):
                self.assertEqual(gate.main(), 0)
            return json.loads(pathlib.Path(tmp, "gate.json").read_text()), opened

    def test_block_needs_the_label_and_the_rest_does_not(self):
        self.assertFalse(self.run_gate("block")[0]["passed"])
        self.assertTrue(self.run_gate("block", [event("labeled", "10:05")])[0]["passed"])
        self.assertTrue(self.run_gate("warn")[0]["passed"])

    def test_a_planned_stack_with_no_verdict_is_not_a_pass_even_with_the_label(self):
        answer, _ = self.run_gate(None, [event("labeled", "10:05")])
        self.assertEqual((answer["passed"], answer["missing"]), (False, ["x"]))

    def test_the_override_is_posted_with_its_approver(self):
        _, opened = self.run_gate("block", [event("labeled", "10:05")], {"CB_CP_URL": "http://cp", "CB_CP_TOKEN": "t"})
        body = json.loads(opened.call_args.args[0].data)
        self.assertEqual((body["overridden"], body["approver"], body["pr_number"]), (True, "someone", 7))

    def test_an_override_that_could_not_be_recorded_does_not_stand(self):
        down = mock.Mock(side_effect=OSError("down"))
        env = {"CB_CP_URL": "http://cp", "CB_CP_TOKEN": "t"}
        self.assertFalse(self.run_gate("block", [event("labeled", "10:05")], env, down)[0]["passed"])
        self.assertTrue(self.run_gate("warn", (), env, down)[0]["passed"], "nothing was overridden, so nothing is hidden")


class Cli(unittest.TestCase):
    def cli(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            plan = pathlib.Path(tmp, "plan.json")
            plan.write_text(text)
            return subprocess.run([sys.executable, str(HERE / "cli.py"), str(plan), "--stack", "s"], capture_output=True, text=True)

    def test_only_a_whole_plan_gets_a_verdict(self):
        for text in ("", "{}", "[]", '{"resource_changes": []}', '{"format_version": "1.2", "terraform_version": "1.15.9", "errored": true}'):
            answer = self.cli(text)
            self.assertEqual((answer.returncode, answer.stdout), (2, ""), text)
        good = self.cli('{"format_version": "1.2", "terraform_version": "1.15.9", "resource_changes": []}')
        self.assertEqual((good.returncode, json.loads(good.stdout)["verdict"]), (0, "pass"))


class Explainer(unittest.TestCase):
    PLAN = {"resource_changes": [{"address": "module.cell.aws_db_instance.this[0]", "change": {"actions": ["delete"], "before": {"password": "hunter2"}}}]}
    ON = {"CB_LLM_BASE_URL": "http://llm", "CB_LLM_MODEL": "any", "CB_LLM_API_KEY": "k"}

    def ask(self, answer):
        with mock.patch.dict("os.environ", self.ON), mock.patch.object(explainer, "complete", answer), mock.patch("sys.stderr", io.StringIO()):
            return explainer.explain(self.PLAN, [])

    def test_off_unless_configured(self):
        with mock.patch.dict("os.environ", {"CB_LLM_BASE_URL": ""}):
            self.assertIsNone(explainer.explain(self.PLAN, []))

    def test_an_invented_address_or_a_failure_is_silence(self):
        self.assertIsNone(self.ask(lambda *_: "It deletes aws_s3_bucket.ledger."))
        self.assertIsNone(self.ask(mock.Mock(side_effect=TimeoutError)))
        self.assertIsNone(self.ask(lambda *_: None))

    def test_a_faithful_answer_is_kept_and_cannot_mention_anyone(self):
        self.assertEqual(self.ask(lambda *_: "@team it deletes aws_db_instance.this[0]."), "team it deletes aws_db_instance.this[0].")

    def test_it_sees_addresses_and_never_values(self):
        seen = mock.Mock(return_value="It deletes a database.")
        self.ask(seen)
        self.assertNotIn("hunter2", seen.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
