import { api, type Recommendations } from "../../lib/api";
import { asOf, money, NO_DATA, number, weights } from "../../lib/format";

export const dynamic = "force-dynamic";

const TONE: Record<string, string> = { merged: "good", pending: "warn" };

export default async function Page() {
  const s = await api<Recommendations>("/steering/recommendations");
  return (
    <>
      <header className="page">
        <h1>Steering</h1>
        <p className="asof">as of {asOf(s.as_of)}. A weekly recommendation, always a pull request, never an action.</p>
      </header>

      {s.recommendations.length === 0 ? (
        <p className="panel none">
          {NO_DATA}: no recommendation has been made. It needs 21 days on which both clouds have a bill, requests and latency.
        </p>
      ) : (
        s.recommendations.map((r) => (
          <section className="panel" key={r.id}>
            <h2>
              {weights(r.current_weights)} to {weights(r.proposed)}{" "}
              <span className={TONE[r.decided] ?? ""}>{r.decided.replace("_", " ")}</span>
            </h2>
            <p className="asof">made {asOf(r.created_at)}, billing data as of {asOf(r.data_as_of)}, {r.model.days} days fitted</p>
            <dl>
              <dt>Estimated saving, variable cost only</dt><dd>{money(r.est_saving_inr_month, r.model.currency)} a month</dd>
              <dt>What decided it</dt><dd>{r.binding_constraint}</dd>
              <dt>Per 1,000 requests, aws</dt><dd>{number(r.model.aws.marginal_per_1k, 4)} ± {number(r.model.aws.marginal_se_per_1k, 4)} {r.model.currency}</dd>
              <dt>Per 1,000 requests, gcp</dt><dd>{number(r.model.gcp.marginal_per_1k, 4)} ± {number(r.model.gcp.marginal_se_per_1k, 4)} {r.model.currency}</dd>
              <dt>Policy backtest, synthetic history</dt><dd>{r.backtest.scenarios} scenarios, {r.backtest.violations} violations</dd>
            </dl>
            {r.pr_url ? <p><a href={r.pr_url}>pull request</a></p> : null}
          </section>
        ))
      )}
    </>
  );
}
