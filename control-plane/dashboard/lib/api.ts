// Server side only: the token never reaches the browser.
export type Overview = {
  as_of: string;
  env: string;
  prometheus_reachable: boolean;
  configured: { weights: Record<string, number>; source: string; applied_at: string } | null;
  observed: Record<string, number> | null;
  cells: { cell: string; cloud: string; availability: number | null; p95_ms: number | null }[];
  parity: { score: number; passed: boolean; taken_at: string; trigger: string } | null;
  last_drill: { from_cell: string; to_cell: string; outcome: string; shift_seconds: number | null; finished_at: string } | null;
};

export type Drill = {
  id: string;
  from_cell: string;
  to_cell: string;
  mode: string;
  outcome: string;
  capacity_ratio: number | null;
  shift_seconds: number | null;
  failback_seconds: number | null;
  burn_rate_max: number | null;
  requests_during: number | null;
  errors_during: number | null;
  started_at: string;
  finished_at: string | null;
};

export type Drills = { as_of: string; env: string; drills: Drill[] };

export type DrillDetail = {
  as_of: string;
  drill: Drill & { capacity_ratio_after_prewarm: number | null; prewarm_seconds: number | null };
  steps: { seq: number; weights: Record<string, number>; burn_rate: number | null; p95_ms: number | null; decision: string; at: string }[];
};

export type TrafficChanges = {
  as_of: string;
  changes: { id: string; weights: Record<string, number>; source: string; pr_url: string | null; drill_id: string | null; applied_at: string }[];
};

export type Finding = {
  check_id: string;
  weight: number;
  cell_values: Record<string, unknown>;
  status: "match" | "diverged" | "excepted" | "unknown";
  note: string | null;
  exception_expires: string | null;
};

export type Parity = {
  as_of: string;
  env: string;
  latest: { score: number; passed: boolean; trigger: string; commit_sha: string | null; taken_at: string } | null;
  findings: Finding[];
  trend: { score: number; passed: boolean; taken_at: string }[];
  expiring: Finding[];
};

export type Cost = {
  as_of: string;
  window_days: number;
  per_service: {
    cell_id: string;
    service: string;
    currency: string;
    effective_cost: number;
    list_cost: number | null;
    requests: number | null;
    cost_per_1k: number | null;
  }[];
  shared_without_share: { cell_id: string; currency: string; cost: number }[];
  unallocated: { provider_name: string; service_name: string | null; currency: string; cost: number }[];
  not_usage: { cell_id: string | null; charge_category: string; currency: string; cost: number }[];
  freshness: { provider_name: string; latest_day: string; ingested_at: string }[];
};

type Marginal = { marginal_per_1k: number; marginal_se_per_1k: number };

export type Recommendations = {
  as_of: string;
  recommendations: {
    id: string;
    current_weights: Record<string, number>;
    proposed: Record<string, number>;
    est_saving_inr_month: number;
    binding_constraint: string;
    model: { aws: Marginal; gcp: Marginal; days: number; currency: string };
    backtest: { scenarios: number; violations: number };
    data_as_of: string;
    pr_url: string | null;
    decided: "pending" | "merged" | "closed" | "no_change";
    created_at: string;
  }[];
};

export type PlanRisk = {
  as_of: string;
  reports: {
    id: string;
    pr_number: number;
    stack: string;
    verdict: "pass" | "warn" | "block";
    overridden: boolean;
    approver: string | null;
    findings: { rule: string; verdict: string; address: string; why: string }[];
    created_at: string;
  }[];
};

export async function api<T>(path: string): Promise<T> {
  const response = await fetch(`${process.env.CP_API_URL}${path}`, {
    cache: "no-store",
    headers: { Authorization: `Bearer ${process.env.CB_CP_TOKEN}` },
  });
  if (!response.ok) throw new Error(`control plane answered ${response.status} for ${path}`);
  return response.json() as Promise<T>;
}
