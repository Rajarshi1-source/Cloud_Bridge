import { api, type DrillDetail } from "../../../lib/api";
import { asOf, count, NO_DATA, number, weights } from "../../../lib/format";

export const dynamic = "force-dynamic";

const seconds = (value: number | null) => (value === null ? NO_DATA : `${value} s`);

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const { as_of, drill, steps } = await api<DrillDetail>(`/drills/${encodeURIComponent(id)}`);
  const measured: [string, string][] = [
    ["Capacity ratio before the shift", number(drill.capacity_ratio)],
    ["Capacity ratio after pre-warm", number(drill.capacity_ratio_after_prewarm)],
    ["Pre-warm", seconds(drill.prewarm_seconds)],
    ["Shift", seconds(drill.shift_seconds)],
    ["Failback", seconds(drill.failback_seconds)],
    ["Highest burn rate on the receiving cell", number(drill.burn_rate_max)],
    ["Gateway requests during the drill", count(drill.requests_during)],
    ["Gateway 5xx during the drill", count(drill.errors_during)],
  ];
  return (
    <>
      <header className="page">
        <h1>{drill.from_cell} to {drill.to_cell}: {drill.outcome}</h1>
        <p className="asof">started {asOf(drill.started_at)}, finished {asOf(drill.finished_at)}, read {asOf(as_of)}</p>
      </header>

      <section className="panel">
        <h2>Measured</h2>
        <table>
          <tbody>
            {measured.map(([what, value]) => <tr key={what}><td>{what}</td><td className="num">{value}</td></tr>)}
          </tbody>
        </table>
      </section>

      <section className="panel">
        <h2>Steps</h2>
        {steps.length === 0 ? <p className="none">No traffic moved: the drill stopped before its first step.</p> : (
          <div className="scroll">
            <table>
              <thead>
                <tr><th>#</th><th>Weights</th><th className="num">Burn rate</th><th className="num">p95 ms</th><th>Decision</th><th>At</th></tr>
              </thead>
              <tbody>
                {steps.map((s) => (
                  <tr key={s.seq}>
                    <td>{s.seq}</td>
                    <td>{weights(s.weights)}</td>
                    <td className="num">{number(s.burn_rate)}</td>
                    <td className="num">{number(s.p95_ms, 1)}</td>
                    <td className={s.decision === "abort" ? "bad" : ""}>{s.decision}</td>
                    <td>{asOf(s.at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}
