import { api, type PlanRisk } from "../../lib/api";
import { asOf, NO_DATA } from "../../lib/format";

export const dynamic = "force-dynamic";

const TONE: Record<string, string> = { pass: "good", warn: "warn", block: "bad" };

export default async function Page() {
  const p = await api<PlanRisk>("/plan-risk/reports");
  return (
    <>
      <header className="page">
        <h1>Plan risk</h1>
        <p className="asof">as of {asOf(p.as_of)}. Rules judge every Terraform plan. A block passes only with a label, and whoever applied it is named here.</p>
      </header>

      {p.reports.length === 0 ? (
        <p className="panel none">{NO_DATA}: no plan has been judged against a live cloud.</p>
      ) : (
        <section className="panel">
          <div className="scroll">
            <table>
              <thead>
                <tr><th>When</th><th>Pull request</th><th>Stack</th><th>Verdict</th><th>Allowed by</th><th>Findings</th></tr>
              </thead>
              <tbody>
                {p.reports.map((r) => (
                  <tr key={r.id}>
                    <td>{asOf(r.created_at)}</td>
                    <td>{r.pr_number}</td>
                    <td>{r.stack}</td>
                    <td className={TONE[r.verdict]}>{r.verdict}</td>
                    <td>{r.approver ?? ""}</td>
                    <td>{r.findings.map((f) => <div key={`${f.rule}-${f.address}`}>{f.address}: {f.why}</div>)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </>
  );
}
