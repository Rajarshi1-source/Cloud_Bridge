-- "No change" is the recommender's usual answer, and is kept: it's the evidence that it looked.
ALTER TABLE steering_recommendations DROP CONSTRAINT steering_recommendations_decided_check;
ALTER TABLE steering_recommendations ADD CONSTRAINT steering_recommendations_decided_check
  CHECK (decided IN ('merged', 'closed', 'pending', 'no_change'));

-- An override nobody can trace is a bypass. One row per plan, so a re-run updates it instead of adding another.
ALTER TABLE plan_risk_reports ADD COLUMN approver text;
ALTER TABLE plan_risk_reports ADD CONSTRAINT plan_risk_override_has_approver CHECK (NOT overridden OR approver IS NOT NULL);
CREATE UNIQUE INDEX plan_risk_one_per_plan ON plan_risk_reports (pr_number, stack, plan_sha256);
